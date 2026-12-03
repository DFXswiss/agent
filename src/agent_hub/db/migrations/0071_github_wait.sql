-- The GitHub quota wait of a session (HOT-52): the item `session_wait` with `cause: github_quota` reports the earliest
-- time an operation of the session that waits for the GitHub account's request quota goes on by itself (null: none
-- waits any more); `github_wait_at` is the device time of that report, an older report changes nothing. The task's
-- attention record shows `working/github_wait` with this time while a live session of it waits (ADR-076, ADR-370).
-- Kept apart from the model-quota wait (`wait_until`, `wait_at`, ADR-081).
ALTER TABLE hub.session ADD COLUMN github_wait_until timestamptz NULL;
ALTER TABLE hub.session ADD COLUMN github_wait_at timestamptz NULL;
