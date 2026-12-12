-- 20261212130515_relay_grant: the session grants a central executor issued for the central model relay, and the outbox item `relay_key` (ADR-538 section 3a)
-- requires: 20261211125621_auto_merge_attempt
-- requires: 20261212103501_orchestrator_claim
--
-- `relay_grant` exists only in use on a central executor (`agent_runner.relay.grants`): one row per issued grant with
-- the SHA-256 of its token - never the token - the session, the boot key it was sealed to and the times. A grant ends
-- (`ended_at`) when the hub no longer lists its session, lists another grant, or the boot key changed; an ended grant
-- is refused. `runner.outbox` accepts the item `relay_key` of a runner that announces `model.relay`: the boot key the
-- guest of a session named last; the kinds of the contract and of this check stay one list.
CREATE TABLE runner.relay_grant (
    grant_id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    boot_key text NOT NULL CHECK (boot_key ~ '^[A-Za-z0-9_-]{43}$'),
    token_digest bytea NOT NULL CHECK (octet_length(token_digest) = 32),
    issued_at timestamptz NOT NULL,
    ended_at timestamptz,
    CHECK (ended_at IS NULL OR ended_at >= issued_at)
);
CREATE INDEX relay_grant_live ON runner.relay_grant (issued_at) WHERE ended_at IS NULL;

ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused',
        'orchestrator_claim', 'relay_key'
    )
);
