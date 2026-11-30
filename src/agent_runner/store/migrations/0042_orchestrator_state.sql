-- The state of a claimed main orchestrator, kept for its move to another VM (ADR-111 section 4; 05-runner.md section
-- 17.7).
--
-- `orchestrator_state`: one row per orchestrator session of this device whose guest gave its tool's state. `ct` is
-- `nonce || AES-256-GCM` under the task owner's credential key `CK_epoch` (never a workgroup key, ADR-082 section 6.6),
-- bound by its AAD to the session, the pairing, the owner and the epoch; `vm_id` is the VM the state was last read
-- from or put into. The row never leaves the device and is deleted with the session's orchestrator row.
CREATE TABLE runner.orchestrator_state (
    session_id uuid PRIMARY KEY REFERENCES runner.orchestrator (session_id) ON DELETE CASCADE,
    pairing_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    epoch bigint NOT NULL CHECK (epoch >= 1),
    ct bytea NOT NULL,
    vm_id text NOT NULL,
    saved_at timestamptz NOT NULL
);
