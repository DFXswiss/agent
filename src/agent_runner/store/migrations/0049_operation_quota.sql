-- Held for GitHub's request quota (HOT-52): a `github.*` operation whose pre-check fails while the GitHub account's
-- quota is used up waits with the reason `github_quota` until the quota's reset, then is checked again and goes on by
-- itself; nobody is asked to do anything, so it has no `waiting` event.
ALTER TABLE runner.operation DROP CONSTRAINT operation_held_reason_check;
ALTER TABLE runner.operation
    ADD CONSTRAINT operation_held_reason_check
        CHECK (held_reason IN ('github_connection', 'github_access', 'github_quota'));
