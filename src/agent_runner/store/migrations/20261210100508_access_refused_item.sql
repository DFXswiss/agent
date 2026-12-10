-- `runner.outbox` accepts the item `access_refused` (ADR-818 section 5, contracts/changes/ADR-818.md): the runner's
-- own check refused the access order of a session, so it provisioned nothing for it. The kinds of the contract and of
-- this check stay one list.
-- requires: 20261210100507_access_observation_item
ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused'
    )
);
