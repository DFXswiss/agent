-- The platform keeps open task branches current with their base (HOT-43, `github.keeper`).
--
-- - `runner.branch_keeper`: one row per session, pull request and base tip the keeper acted on - `merged` (it merged
--   the base into the branch itself, `merge_sha`, and updated the workspace), `stale` (merged, but the workspace
--   import failed), `conflict` (the merge has conflicts, `conflicts` lists them) or `behind` (the base merges cleanly,
--   but the session's workspace holds work that is not on the branch). The row makes every base tip one action and
--   one notice; `notified_at` is when the session got the notice, `created_at` also stamps the notice's prompt ID.
-- - `runner.platform_prompt.cause` (HOT-28, migrations 0040 and 0041) also takes `branch`: the notice is a platform
--   prompt that acts for the person of the session's last turn, like the continuations.
CREATE TABLE runner.branch_keeper (
    session_id uuid NOT NULL,
    repo text NOT NULL,
    number integer NOT NULL CHECK (number > 0),
    base_sha text NOT NULL,
    head_sha text NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('merged', 'stale', 'conflict', 'behind')),
    merge_sha text,
    conflicts jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    notified_at timestamptz,
    PRIMARY KEY (session_id, repo, number, base_sha)
);

ALTER TABLE runner.platform_prompt DROP CONSTRAINT platform_prompt_cause_check;
ALTER TABLE runner.platform_prompt ADD CONSTRAINT platform_prompt_cause_check
    CHECK (cause IN ('credit', 'model', 'retry', 'branch'));
