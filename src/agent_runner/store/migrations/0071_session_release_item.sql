-- `runner.outbox` accepts the item `session_release` (ADR-631 sections 3 and 6, contracts/changes/ADR-631.md): the
-- answer to the release request of a main session. The runner sends it only to a hub that sends `capacity_move`.
ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release'
    )
);
