-- 20261210100510_access_limits: what the runners observed of the model accesses and the limits the hub keeps from it (KONZEPT
-- E-73, ADR-818 section 6; 02-data-model.md section 2.4, contracts/changes/ADR-818.md).
-- requires: 20261210090918_cpu_health
--
-- `hub.access_observation` is the append-only record of the facts: one row per `access_observation` item a device
-- pushed (the provider's answer `401`, `403`, `429`, `402` or `model_not_in_plan` to a request of a session on the
-- access of its order `seq`), and one row `success` when an answered request ends an open streak of `429` answers.
-- `access_key` names the access the order stood for - the record ID of a further subscription, `operator:` and the
-- label of a token file, `own:` and the owner of an own subscription, `dfxkey:` and the device of a per-device DFX
-- key; NULL for an access that cannot run out - and `effect` what the hub made of the fact (`deferred`, `counted`,
-- `blocked`, `exhausted`, `refused_model`, `grace`, `limited`, `none`, `success`).
--
-- `hub.access_limit` holds the limits: `exhausted` (used up until `until`: a streak of `429` answers, or the `402` of
-- a DFX key), `blocked` (the provider refused the credential; for a record until its version differs from `identity`,
-- for a token file until a reading taken after the block), `deferred` (no new placement until `until`),
-- `refused_model` (the access does not cover `model`, until `until` or a new version of the record) and
-- `runner_refused` (the runner's own check refused the order on `device_id`; written from step 3 of ADR-818 on). A
-- limit ends by its `until`, by a new version of its record or by `ended_at`, which a newer fact sets (a reading that
-- carries the provider's own figures, a reading of a blocked file). The hub does not delete (E-66): the grants hold
-- no DELETE, the record of the observations no UPDATE either, and sessions, organizations and devices are plain IDs
-- without a foreign key.
--
-- The outbox receipts accept the item kind `access_observation`. Every change is additive: the previous hub code
-- starts on this schema and never reads the new tables.

CREATE TABLE hub.access_observation (
  id          uuid        PRIMARY KEY,
  session_id  uuid        NOT NULL,
  seq         integer     NOT NULL CHECK (seq >= 1),
  org_id      uuid        NOT NULL,
  device_id   uuid        NOT NULL,
  access_key  text        NULL CHECK (char_length(access_key) BETWEEN 1 AND 128),
  status      text        NOT NULL CHECK (status IN ('401', '403', '429', '402', 'model_not_in_plan', 'success')),
  model       text        NULL CHECK (char_length(model) BETWEEN 1 AND 128),
  effect      text        NOT NULL CHECK (effect ~ '^[a-z][a-z_]{{0,31}}$'),
  at          timestamptz NOT NULL,
  received_at timestamptz NOT NULL
);
CREATE INDEX access_observation_key ON hub.access_observation (access_key, at) WHERE access_key IS NOT NULL;
CREATE INDEX access_observation_session ON hub.access_observation (session_id, at);
CREATE INDEX access_observation_org ON hub.access_observation (org_id, received_at);

CREATE TABLE hub.access_limit (
  id          uuid        PRIMARY KEY,
  access_key  text        NOT NULL CHECK (char_length(access_key) BETWEEN 1 AND 128),
  kind        text        NOT NULL CHECK (kind IN ('exhausted', 'blocked', 'deferred', 'refused_model',
                                                   'runner_refused')),
  model       text        NULL CHECK (char_length(model) BETWEEN 1 AND 128),
  identity    text        NULL CHECK (char_length(identity) BETWEEN 1 AND 128),
  at          timestamptz NOT NULL,
  until       timestamptz NULL,
  ended_at    timestamptz NULL,
  org_id      uuid        NOT NULL,
  session_id  uuid        NOT NULL,
  device_id   uuid        NOT NULL,
  created_at  timestamptz NOT NULL,
  CHECK ((kind = 'refused_model') = (model IS NOT NULL))
);
CREATE INDEX access_limit_key ON hub.access_limit (access_key, at);
CREATE INDEX access_limit_org ON hub.access_limit (org_id, created_at);

REVOKE ALL ON hub.access_observation FROM PUBLIC;
REVOKE ALL ON hub.access_limit FROM PUBLIC;
GRANT SELECT, INSERT ON hub.access_observation TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.access_limit TO {writer};

ALTER TABLE hub.outbox_receipt DROP CONSTRAINT outbox_receipt_item_kind_check;
ALTER TABLE hub.outbox_receipt ADD CONSTRAINT outbox_receipt_item_kind_check CHECK (item_kind IN (
  'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics', 'audit', 'wrap',
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait',
  'session_release', 'child_prompt', 'job_memory', 'access_observation'));
