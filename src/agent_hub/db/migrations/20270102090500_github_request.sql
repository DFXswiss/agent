-- 20270102090500_github_request: the device request an agent with full access reaches GitHub with (ADR-5867)
-- requires: 20270101185200_browser_operate
--
-- `github.request` is sealed for the central executor, so nothing of its content is in this table. `permitted_at` is the
-- once-marker of its one permission (`agent_hub.githubrequests.store.permit`): a request that has it is never permitted
-- again and no later request takes its place. Additive: every row the previous hub code writes is admitted, and that
-- code neither reads nor writes the column.

ALTER TABLE hub.device_request ADD COLUMN permitted_at timestamptz;
ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link', 'model.check', 'model.login',
    'program.login', 'github.release_review', 'github.person_act', 'browser.operate', 'github.request'));
