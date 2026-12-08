-- `runner.outbox` accepts the item `access_observation` (ADR-818 section 6, contracts/changes/ADR-818.md): what the
-- gateway of a session observed of its model access. No runner sends it yet: the access order it refers to comes with
-- step 3 of ADR-818 section 14; the kinds of the contract and of this check stay one list.
ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt', 'access_observation'
    )
);
