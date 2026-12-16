-- 20261216122457_central_channel: the archive channel addresses of the central executors and the lists of central api 3 (ADR-538 section 4b, step P4)
-- requires: 20261212181624_outbox_receipt_relay_key
-- requires: 20261216063512_operation_handover
--
-- Rule E-62, ADR-538 section 4b point 3; 02-data-model.md section 2.7, 03-api.md sections 4.16a and 6.1.
--
-- - `central_channel`: the URL of a central executor's archive channel, its setting `ARCHIVE_URL`, as it reported it
--   (outbox item `central_channel`, taken only from a valid central executor; `agent_hub.central.channel`). Routing
--   metadata: appended, never changed or deleted (E-66); the newest row of an executor counts. The device column
--   carries no foreign key, like `hub.central_certificate`.
-- - Three partial indexes of `central_transfer` for the lists of the section `central` `api` 3
--   (`agent_hub.central.device_state`): the open pre-check requests of an executor (`checks`), its open requests for
--   re-delivery (`redeliveries`) and the values that came for a session's device (`transfers`), each read by its
--   time within the 30 minutes the relay holds a value. `central_transfer` has no rows in production yet (no runner
--   hands an operation over, D-538-2), so the indexes are built at once.
-- - The outbox receipts accept the item kind `central_channel`: the check is created again with every kind it
--   accepted before and `central_channel`; the kinds of the contract and of this check stay one list.
--
-- Every change is additive: the previous hub code starts on this schema and ignores the new table and indexes.

CREATE TABLE hub.central_channel (
  id          bigserial   PRIMARY KEY,
  executor_id uuid        NOT NULL,
  url         text        NOT NULL CHECK (url ~ '^https://[!-~]+$' AND length(url) <= 2048),
  reported_at timestamptz NOT NULL
);

-- the newest address of an executor (`agent_hub.central.channel.newest`, the lateral join of `transfers`)
CREATE INDEX central_channel_executor ON hub.central_channel (executor_id, id DESC);

CREATE INDEX central_transfer_check ON hub.central_transfer (executor_id, at, id)
  WHERE step = 'came' AND kind = 'params';
CREATE INDEX central_transfer_redeliver ON hub.central_transfer (executor_id, at, id)
  WHERE step = 'redeliver';
CREATE INDEX central_transfer_device ON hub.central_transfer (device_id, at, id)
  WHERE step = 'came' AND kind <> 'params';

REVOKE ALL ON hub.central_channel FROM PUBLIC;
GRANT SELECT, INSERT ON hub.central_channel TO {writer};
GRANT USAGE ON SEQUENCE hub.central_channel_id_seq TO {writer};

ALTER TABLE hub.outbox_receipt DROP CONSTRAINT outbox_receipt_item_kind_check;
ALTER TABLE hub.outbox_receipt ADD CONSTRAINT outbox_receipt_item_kind_check CHECK (item_kind IN (
  'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics', 'audit', 'wrap',
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait',
  'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused', 'orchestrator_claim',
  'relay_key', 'central_channel'));
