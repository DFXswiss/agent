-- `runner.outbox` accepts the item `access_observation` (ADR-818 section 6, contracts/changes/ADR-818.md): what the
-- gateway of a session observed of the model access its order names (`agent_runner.model.orders.observed`, ADR-818
-- section 14 step 3); the kinds of the contract and of this check stay one list.
-- requires: 20261210090917_job_memory
ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt', 'job_memory', 'access_observation'
    )
);
