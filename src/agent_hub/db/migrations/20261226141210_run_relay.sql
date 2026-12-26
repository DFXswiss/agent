-- 20261226141210_run_relay: Model access of a placed test run through a grant of the central model relay of its own (ADR-2970)
-- requires: 20261219103000_run_placement
-- requires: 20261212130513_relay_grants
-- requires: 20261216122457_central_channel
--
-- - `run_relay_ask`: the model access a `test.run` asked for with its first ticket - at most four models and a limit of
--   tokens. The hub cannot read the operation's sealed parameters, so both travel in clear with the ticket; the row
--   binds them to the operation (`agent_hub.runplace.relay.bind`).
-- - `run_relay_key`: the public key the VM of an attempt made for its grant, as the attempt's target reported it while
--   the attempt was live; one per attempt.
-- - `run_relay_grant`: the grant a central executor issued for the attempt (`POST /v1/device/run-relay-grants`),
--   ciphertext sealed to that key which neither the hub nor a runner can open; one per attempt for good, so an attempt
--   never has two tokens. The executor column carries no foreign key, like `hub.relay_grant`.
-- - The outbox receipts accept the item kind `run_usage`: the check is created again with every kind it accepted before
--   and `run_usage`. NOT VALID: every stored row met the former, narrower list, so no scan of the receipts is needed.
--
-- The three tables are records: the writer may only insert (E-66). A session's own keys and grants (`hub.relay_key`,
-- `hub.relay_grant`) are other tables, so a run never replaces the grant of its session. Every change is additive: the
-- previous hub code runs on this schema.

CREATE TABLE hub.run_relay_ask (
  operation_id uuid        PRIMARY KEY,
  session_id   uuid        NOT NULL REFERENCES hub.session (id),
  models       text[]      NOT NULL CHECK (cardinality(models) BETWEEN 1 AND 4 AND array_position(models, NULL) IS NULL),
  max_tokens   bigint      NOT NULL CHECK (max_tokens BETWEEN 1 AND 20000000),
  created_at   timestamptz NOT NULL
);
CREATE INDEX run_relay_ask_session ON hub.run_relay_ask (session_id);

CREATE TABLE hub.run_relay_key (
  placement_id uuid        PRIMARY KEY REFERENCES hub.run_placement (id),
  session_id   uuid        NOT NULL REFERENCES hub.session (id),
  run_key      bytea       NOT NULL CHECK (octet_length(run_key) = 32),
  reported_at  timestamptz NOT NULL
);
CREATE INDEX run_relay_key_session ON hub.run_relay_key (session_id);

CREATE TABLE hub.run_relay_grant (
  placement_id uuid        PRIMARY KEY REFERENCES hub.run_relay_key (placement_id),
  grant_id     uuid        NOT NULL UNIQUE,
  session_id   uuid        NOT NULL REFERENCES hub.session (id),
  executor_id  uuid        NOT NULL,
  sealed       bytea       NOT NULL CHECK (octet_length(sealed) BETWEEN 48 AND 3072),
  created_at   timestamptz NOT NULL
);
CREATE INDEX run_relay_grant_session ON hub.run_relay_grant (session_id);

REVOKE ALL ON hub.run_relay_ask, hub.run_relay_key, hub.run_relay_grant FROM PUBLIC;
GRANT SELECT, INSERT ON hub.run_relay_ask, hub.run_relay_key, hub.run_relay_grant TO {writer};

ALTER TABLE hub.outbox_receipt DROP CONSTRAINT outbox_receipt_item_kind_check;
ALTER TABLE hub.outbox_receipt ADD CONSTRAINT outbox_receipt_item_kind_check CHECK (item_kind IN (
  'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics', 'audit', 'wrap',
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait',
  'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused', 'orchestrator_claim',
  'relay_key', 'central_channel', 'run_usage')) NOT VALID;
