-- 20270101080000_operation_creation: indexes for the question which session opened a pull request found again (follow-up of #5010)
--
-- `agent_runner.operations.creations.settle` runs before every question of the CI controller for a creator and in every
-- round of link registrations. Without an index it read the whole operation history of the device each time.
-- `operation_undecided` holds the undecided finds alone, a handful of rows. `operation_creation` holds the creations by
-- repository, head and base in every state, since a running or failed one of another session may have opened the pull
-- request as well (`creations.OTHER`); the indexes of the reused branches hold succeeded rows only.
-- They hold only references - operation, repository, head, base - never content.
CREATE INDEX operation_undecided ON runner.operation (id)
    WHERE type = 'github.create_pull_request' AND state = 'succeeded' AND result ? 'undecided_at';
CREATE INDEX operation_creation ON runner.operation (lower(params->>'repo'), (params->>'head'), (params->>'base'))
    WHERE type = 'github.create_pull_request';
