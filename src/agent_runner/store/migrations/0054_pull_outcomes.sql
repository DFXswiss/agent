-- What became of the pull requests this device's tasks opened (HOT-53, `contexts.outcomes`).
--
-- - `runner.context_pr_link.epoch`/`tag`: the epoch and tag a registration used at the hub (ADR-072 section 8); NULL
--   for a link registered before this migration (the outcomes find it under every epoch the device holds).
-- - `runner.pr_outcome`: one row per succeeded `github.create_pull_request` of this device - the state read at GitHub
--   (`outcome` `open`, `merged` or `closed` with GitHub's time `outcome_at`, `checked_at` the time of the read), the
--   link the hub found for it (`epoch`, `tag`) and the hub's last answer for its task (`task_state` `completed`,
--   `closed` or `open`, `waiting` the step of the rule that did not hold, `reported_at`; `unknown` for a pull request
--   whose link the hub did not find). A merged or closed pull request is never read again; a task the hub answered
--   `completed` or `closed` is never reported again.
ALTER TABLE runner.context_pr_link ADD COLUMN epoch integer CHECK (epoch >= 1);
ALTER TABLE runner.context_pr_link ADD COLUMN tag text;

CREATE TABLE runner.pr_outcome (
    operation_id uuid PRIMARY KEY,
    outcome text CHECK (outcome IN ('open', 'merged', 'closed')),
    outcome_at timestamptz,
    checked_at timestamptz,
    epoch integer CHECK (epoch >= 1),
    tag text,
    task_state text CHECK (task_state IN ('completed', 'closed', 'open', 'unknown')),
    waiting text,
    reported_at timestamptz,
    CHECK ((outcome IN ('merged', 'closed')) = (outcome_at IS NOT NULL))
);
