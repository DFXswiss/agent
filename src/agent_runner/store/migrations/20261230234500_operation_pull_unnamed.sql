-- 20261230234500_operation_pull_unnamed: an index that reads the rows of a pull request that name no branch and no ID of its head's repository without their task (follow-up of #4532)
-- requires: 20261230131500_operation_pull_seen
--
-- `agent_runner.contexts.store.pull_of_branch` reads a number with many closings, reopenings and reads as its classes
-- (`store._reduced`). A row that names no branch and no ID of the head's repository is never a row of the scope and
-- proves no fact, so the rule reads of it only its time, type and state: `operation_pull_unnamed` holds repository,
-- number, type, state and time of such rows, so the rows of any number of tasks are read as one class per type and
-- state, the first and the last of each in each stretch of time (`store._PICKED`, Review 2 of #4532: read per task,
-- the steps grew with the tasks times the pull requests of the number).
-- It holds only references - repository, number, type, state, time - never content.
CREATE INDEX operation_pull_unnamed ON runner.operation (
    lower(params->>'repo'),
    (params->>'number'),
    type,
    (COALESCE(CASE type WHEN 'github.update_issue' THEN params->>'state'
        WHEN 'github.get_pull_request' THEN result->>'state'
        WHEN 'github.get_issue' THEN CASE WHEN result->>'pull_request' = 'true' THEN result->>'state' END END, '')),
    created_at
) WHERE state = 'succeeded'
    AND type IN ('github.update_issue', 'github.get_pull_request', 'github.get_issue', 'github.merge_base')
    AND jsonb_typeof(params->'number') = 'number'
    AND COALESCE(CASE type WHEN 'github.get_pull_request' THEN result->'head'->>'ref'
        WHEN 'github.merge_base' THEN result->>'branch' END, '') = ''
    AND COALESCE(CASE WHEN type IN ('github.get_pull_request', 'github.merge_base') THEN result->>'head_repo_id' END, '')
        = '';
