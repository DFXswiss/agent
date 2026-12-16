-- 20261216020141_central_transfer: the routes, pre-checks and transfers of handed-over operations, metadata only (ADR-538 section 4b, step P4)
-- requires: 20261215193222_minted_handover
--
-- Rule E-62, ADR-538 section 4b; 02-data-model.md section 2.7, 03-api.md section 4.16a. The content of a handed-over
-- operation passes the hub only in the transfer relay, a store in the memory of the hub's process
-- (`agent_hub.central.transfer`); it is never written to a table. These two tables keep only what the hub decides
-- with and what must outlive a restart of the hub, so a receiver tells "not there yet" from "lost" by the hub's answer
-- (`agent_hub.central.transfers`, rule E-76):
--
-- - `central_route`: the central executor the hub named for an operation before its pre-check
--   (`POST /v1/device/central-checks/route`), with the certification `executor_seq` the guest seals to; a new route
--   of the same operation is a new row, the newest row counts.
-- - `central_transfer`: every value that came into the relay (`step` `came`: the pre-check request's items, kind
--   `params`, from the session's device; the pre-check answer, the git metadata answer, the result and `result_gone`
--   from the executor), every value a receiver took (`taken`) and every request for re-delivery (`redeliver`, with
--   the session's current boot key and the requesting device's signature over it, which the executor verifies).
--   `device_id` is the session's device: the sender of `params`, the receiver of the other kinds, the requester of
--   a re-delivery.
--
-- Nothing of the content: no item, no seal, no size. Appended, never changed or deleted (E-66): the writer may only
-- insert. The device columns carry no foreign key, like `hub.minted_handover`; the session's column selects the rows
-- of an org's export. New tables only: nothing existing changes.

CREATE TABLE hub.central_route (
  id           bigserial   PRIMARY KEY,
  operation_id uuid        NOT NULL,
  session_id   uuid        NOT NULL,
  device_id    uuid        NOT NULL,
  type         text        NOT NULL CHECK (type ~ '^[a-z][a-z_]*(\.[a-z][a-z_]*)+$' AND length(type) <= 64),
  executor_id  uuid        NOT NULL,
  executor_seq bigint      NOT NULL CHECK (executor_seq >= 0),
  routed_at    timestamptz NOT NULL
);

-- the newest route of an operation (every route of the protocol reads it)
CREATE INDEX central_route_operation ON hub.central_route (operation_id, id DESC);

CREATE TABLE hub.central_transfer (
  id           bigserial   PRIMARY KEY,
  operation_id uuid        NOT NULL,
  session_id   uuid        NOT NULL,
  step         text        NOT NULL CHECK (step IN ('came', 'taken', 'redeliver')),
  kind         text        NULL CHECK (kind IN ('params', 'check', 'gitstate', 'result', 'result_gone')),
  device_id    uuid        NOT NULL,
  executor_id  uuid        NOT NULL,
  boot_key     bytea       NULL CHECK (octet_length(boot_key) = 32),
  boot_sig     bytea       NULL CHECK (octet_length(boot_sig) = 64),
  at           timestamptz NOT NULL,
  CHECK ((step = 'redeliver') = (kind IS NULL)),
  CHECK ((step = 'redeliver') = (boot_key IS NOT NULL) AND (step = 'redeliver') = (boot_sig IS NOT NULL))
);

-- the record of one operation, in the order it was written (`peek` reads it whole: a handful of rows)
CREATE INDEX central_transfer_operation ON hub.central_transfer (operation_id, id);

REVOKE ALL ON hub.central_route, hub.central_transfer FROM PUBLIC;
GRANT SELECT, INSERT ON hub.central_route, hub.central_transfer TO {writer};
GRANT USAGE ON SEQUENCE hub.central_route_id_seq, hub.central_transfer_id_seq TO {writer};
