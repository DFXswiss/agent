-- 20261230062000_operation_pull_branch: indexes of the pull requests a branch names and of the merge preparations of a pull request in runner.operation, so the pull request of a push reads no operation of other branches (#4461)
-- requires: 20261224091000_operation_pull_state
--
-- `agent_runner.contexts.store.pull_of_branch` finds the candidate pull requests of a branch by the rows that name it
-- with the branch (`store.BRANCH_OF`): a succeeded `github.create_pull_request` (`params.head`),
-- `github.get_pull_request` (`result.head.ref`) or `github.merge_base` (`result.branch`) - `operation_pull_branch`,
-- entered by repository and
-- branch. It then reads every row of those numbers; those of `github.merge_base`, which prove the pull request open at
-- their time, by `operation_pull_prepared` (the other types by `operation_pull_state` and `operation_pull_created`).
-- Both hold only references - type, repository, branch name, number, time - never content.
CREATE INDEX operation_pull_branch ON runner.operation (
    lower(params->>'repo'),
    (CASE type WHEN 'github.create_pull_request' THEN params->>'head'
        WHEN 'github.get_pull_request' THEN result->'head'->>'ref' ELSE result->>'branch' END)
) WHERE state = 'succeeded' AND type IN ('github.create_pull_request', 'github.get_pull_request', 'github.merge_base');
CREATE INDEX operation_pull_prepared ON runner.operation (lower(params->>'repo'), (params->>'number'), created_at)
    WHERE state = 'succeeded' AND type = 'github.merge_base';
