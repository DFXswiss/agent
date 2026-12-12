-- 20261212103501_orchestrator_claim: the measured claim of a session orchestrator and its outbox item (ADR-320 section 4)
-- requires: 20261210100508_access_refused_item
-- requires: 0049_orchestrator_state
--
-- `runner.orchestrator.claim` is what this device last reported to the hub of the claim in the session's VM (the outbox
-- item `orchestrator_claim`: `claimed` or `missing`), `claim_outcome` the outcome of the last restore the hub ordered
-- that went with it; both NULL until the first report and again for a new pairing of the session.
-- `runner.orchestrator_state.state_sha256` is the SHA-256 of the kept state's plaintext, so a state the guest changed
-- is kept again instead of the one read at the claim; NULL for a row of before this change (kept again at the next
-- read). `runner.outbox` accepts the item `orchestrator_claim`; the kinds of the contract and of this check stay one
-- list.
ALTER TABLE runner.orchestrator ADD COLUMN claim text NULL CHECK (claim IN ('claimed', 'missing'));
ALTER TABLE runner.orchestrator ADD COLUMN claim_outcome text NULL;
ALTER TABLE runner.orchestrator_state ADD COLUMN state_sha256 text NULL;
ALTER TABLE runner.outbox DROP CONSTRAINT outbox_item_kind_check;
ALTER TABLE runner.outbox ADD CONSTRAINT outbox_item_kind_check CHECK (
    item_kind IN (
        'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics',
        'audit', 'wrap', 'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage',
        'session_wait', 'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused',
        'orchestrator_claim'
    )
);
