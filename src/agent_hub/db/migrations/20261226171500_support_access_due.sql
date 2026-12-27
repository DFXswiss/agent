-- 20261226171500_support_access_due: The first accesses of support persons whose notifications are still to be written, so a request writes none (ADR-096, ADR-1191)
-- requires: 0038_support
--
-- The first access of a support person under a release is recorded in `support_access` by the request that reads, and
-- the admins of the organization and the member that released the workgroup are notified of it once. One request can be
-- the first access of a thousand released workgroups (`GET /v1/monitors`): with their notifications in it, it took more
-- than 100 ms. The request now records the accesses and, in the same transaction, one row here per organization; the job
-- `support.tell_access` (`agent_hub.support.jobs`) writes the notifications and removes the row in one transaction, so
-- each access is told once, also after a crash.
--
-- - `wg_ids`: the workgroups whose first access is not told yet, never none; the job takes them off step by step.
-- - `at`: the time of the access (`support_access.first_at` of the same transaction, the time of the notifications).
--
-- Additive only: a new table, empty. The previous hub code neither reads nor writes it and notifies in the request; the
-- accesses it recorded are told already. The table holds only what waits, so the job reads it without an index.

CREATE TABLE hub.support_access_due (
  id      uuid        PRIMARY KEY,
  org_id  uuid        NOT NULL,
  user_id uuid        NOT NULL,
  wg_ids  uuid[]      NOT NULL CHECK (cardinality(wg_ids) >= 1),
  at      timestamptz NOT NULL
);

REVOKE ALL ON hub.support_access_due FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.support_access_due TO {writer};
