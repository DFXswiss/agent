-- 20261230131500_operation_pull_seen: indexes that let the pull request of a push step over the rows of one pull request instead of reading them all (Review 2 of #4461)
-- requires: 20261230062000_operation_pull_branch
--
-- `agent_runner.contexts.store.pull_of_branch` reads the numbers a branch names by `operation_pull_named`: repository,
-- branch (`store.BRANCH_OF`), number (`store.NUMBER_OF`) and task, so it takes one step of the index for each number
-- and each test of the task, however many rows name the branch. It reads the rows that observe a pull request of a
-- number (closings, reads, merge preparations) by `operation_pull_seen`: repository, number, then the class of a row -
-- type, branch, state, ID of the head's repository ('' for none), task - and its time, so a number with many rows is read
-- as its classes, the first and the last row of each class in each stretch of time (`store._reduced`).
-- Both hold only references - type, repository, branch name, number, state, repository ID, task, time - never content.
-- The indexes of `20261230062000_operation_pull_branch` and `20261224091000_operation_pull_state` stay: other reads use
-- `operation_pull_state` (`operations.records.pull_read`).
CREATE INDEX operation_pull_named ON runner.operation (
    lower(params->>'repo'),
    (CASE type WHEN 'github.create_pull_request' THEN params->>'head'
        WHEN 'github.get_pull_request' THEN result->'head'->>'ref' ELSE result->>'branch' END),
    (CASE type WHEN 'github.create_pull_request' THEN result->>'number' ELSE params->>'number' END),
    task_id
) WHERE state = 'succeeded' AND type IN ('github.create_pull_request', 'github.get_pull_request', 'github.merge_base')
    AND jsonb_typeof(CASE type WHEN 'github.create_pull_request' THEN result->'number' ELSE params->'number' END)
    = 'number';
CREATE INDEX operation_pull_seen ON runner.operation (
    lower(params->>'repo'),
    (params->>'number'),
    type,
    (COALESCE(CASE type WHEN 'github.get_pull_request' THEN result->'head'->>'ref'
        WHEN 'github.merge_base' THEN result->>'branch' END, '')),
    (COALESCE(CASE type WHEN 'github.update_issue' THEN params->>'state'
        WHEN 'github.get_pull_request' THEN result->>'state'
        WHEN 'github.get_issue' THEN CASE WHEN result->>'pull_request' = 'true' THEN result->>'state' END END, '')),
    (COALESCE(CASE WHEN type IN ('github.get_pull_request', 'github.merge_base') THEN result->>'head_repo_id' END, '')),
    task_id,
    created_at
) WHERE state = 'succeeded'
    AND type IN ('github.update_issue', 'github.get_pull_request', 'github.get_issue', 'github.merge_base')
    AND jsonb_typeof(params->'number') = 'number';
