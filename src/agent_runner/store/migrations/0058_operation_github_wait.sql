-- Held while GitHub does not answer properly (HOT-52): a `github.*` operation whose pre-check failed because GitHub was
-- unreachable or answered with a server error (after a quota's reset every waiting step asks GitHub at once) waits
-- with the reason `github_unavailable` and is checked again shortly, instead of being rejected with `upstream_error`;
-- nobody is asked to do anything, so it has no `waiting` event.
ALTER TABLE runner.operation DROP CONSTRAINT operation_held_reason_check;
ALTER TABLE runner.operation
    ADD CONSTRAINT operation_held_reason_check
        CHECK (held_reason IN ('github_connection', 'github_access', 'github_quota', 'github_unavailable'));
