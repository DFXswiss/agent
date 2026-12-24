-- 20261224091000_operation_pull_state: indexes of the observed state of a pull request in runner.operation, so a reused branch reads the newest observation of each candidate by index (#2439)
--
-- `agent_runner.contexts.store.pull_of_branch` with `open_only` (a push or rebase of a pull request outside the core
-- repositories while the hub keeps them) leaves out a candidate pull request whose newest observed state at the push is
-- `closed` (`store.OPEN_NOW`). Each observation is one probe of the newest row of its kind for the candidate's number:
-- `operation_pull_state` serves the succeeded `github.update_issue`, `github.get_pull_request` and `github.get_issue`
-- (number in `params`), `operation_pull_created` the succeeded `github.create_pull_request` (number in `result`), also
-- joined with its `runner.pr_outcome`. Both hold only references - type, repository, number, time - never content.
CREATE INDEX operation_pull_state ON runner.operation (type, lower(params->>'repo'), (params->>'number'), created_at)
    WHERE state = 'succeeded' AND type IN ('github.update_issue', 'github.get_pull_request', 'github.get_issue');
CREATE INDEX operation_pull_created ON runner.operation (lower(params->>'repo'), (result->>'number'), created_at)
    WHERE state = 'succeeded' AND type = 'github.create_pull_request';
