-- `runner.outbox` accepts the item `child_prompt` (ADR-631 section 7, contracts/changes/ADR-631.md): an instruction of
-- a child whose parent runs on another device. The runner sends it only to a hub that sends `capacity_move`.
ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt'
    )
);
