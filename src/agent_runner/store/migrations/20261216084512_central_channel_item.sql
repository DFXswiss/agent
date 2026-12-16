-- 20261216084512_central_channel_item: the outbox accepts the item central_channel of a central executor (ADR-538 section 4b point 3)
-- requires: 20261212130515_relay_grant
-- requires: 20261215223519_auto_merge_attempt_head_sha
--
-- `runner.outbox` accepts the item `central_channel {url, at}`: a central executor reports the address of its archive
-- channel, its setting `ARCHIVE_URL` (`agent_runner.central.channel`). The check is created again with every kind it
-- accepted before and `central_channel`; the kinds of the contract and of this check stay one list. Every change is
-- additive.
ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused',
        'orchestrator_claim', 'relay_key', 'central_channel'
    )
);
