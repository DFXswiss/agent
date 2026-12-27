-- 20261226141211_run_grant: The grants of placed test runs a central executor issued, and the outbox item run_usage (ADR-2970)
-- requires: 20261212130515_relay_grant
-- requires: 20261216084512_central_channel_item
--
-- `run_grant` exists only in use on a central executor (`agent_runner.relay.runs`): one row per attempt of a placed test
-- run (`placement_id`) with the SHA-256 of its token - never the token - the key it was sealed to, the tokens its
-- requests used so far and the times. A grant ends (`ended_at`) when the hub no longer lists its run and at the latest
-- 90 minutes after it was issued; an ended grant is refused and its attempt never gets a second one. It is a table of
-- its own beside `relay_grant`, whose rows end when the hub lists no session for them.
-- `runner.outbox` accepts the item `run_usage`: the check is created again with every kind it accepted before and
-- `run_usage`; the kinds of the contract and of this check stay one list. Every change is additive.
CREATE TABLE runner.run_grant (
    grant_id uuid PRIMARY KEY,
    placement_id uuid NOT NULL UNIQUE,
    run_key text NOT NULL CHECK (run_key ~ '^[A-Za-z0-9_-]{43}$'),
    token_digest bytea NOT NULL CHECK (octet_length(token_digest) = 32),
    used_tokens bigint NOT NULL DEFAULT 0 CHECK (used_tokens >= 0),
    issued_at timestamptz NOT NULL,
    ended_at timestamptz,
    CHECK (ended_at IS NULL OR ended_at >= issued_at)
);
CREATE INDEX run_grant_live ON runner.run_grant (issued_at) WHERE ended_at IS NULL;

ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused',
        'orchestrator_claim', 'relay_key', 'central_channel', 'run_usage'
    )
);
