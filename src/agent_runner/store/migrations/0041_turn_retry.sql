-- Turns a retryable model error ended are continued by the platform (FIX-02).
--
-- - `runner.turn_retry`: the main sessions whose last turn Claude Code ended with a retryable model error
--   (`StopFailure` `rate_limit`, `overloaded`, `server_error`): `due_at` is when the platform continues the turn,
--   `attempts` the continuations handed over since the last turn that ended normally, `continued_at` when the last
--   one was handed over (NULL: still due).
-- - `runner.platform_prompt.cause` (HOT-28, migration 0040) also takes `retry`: the continuation after a model rate
--   limit (`model.retry`) is stored with the person of the interrupted turn like the other continuations.
CREATE TABLE runner.turn_retry (
    session_id uuid PRIMARY KEY,
    stop_error text NOT NULL CHECK (stop_error IN ('rate_limit', 'overloaded', 'server_error')),
    failed_at timestamptz NOT NULL,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    due_at timestamptz NOT NULL,
    continued_at timestamptz
);

ALTER TABLE runner.platform_prompt DROP CONSTRAINT platform_prompt_cause_check;
ALTER TABLE runner.platform_prompt ADD CONSTRAINT platform_prompt_cause_check
    CHECK (cause IN ('credit', 'model', 'retry'));
