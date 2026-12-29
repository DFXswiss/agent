-- 20261229150000_admin_merge_request: a merge request of an admin needs no merge grant (ADR-1660, amendment of 2026-12-29)
-- requires: 20261228123000_person_acts
--
-- A person's request (`actor_kind` `user`) of the origin `api` may name neither a grant nor an act: an active admin of the
-- organization asks without one into a base that is no release base (`agent_hub.merging.grants.admin_merges`, which the
-- executor asks again right before the write). A request into `staging` or `main`, and every one of the origin
-- `release`, still names its grant or its act.
--
-- Additive: the check only widens, so every stored row fits it; it is added NOT VALID, so the table is not scanned under
-- the lock. The previous hub code writes no such row, and its executor refuses one (`grant_revoked`) without a write.

ALTER TABLE hub.merge_request DROP CONSTRAINT merge_request_check1;
ALTER TABLE hub.merge_request ADD CONSTRAINT merge_request_check1
  CHECK (actor_kind <> 'user' OR (origin IN ('api', 'release') AND (grant_id IS NOT NULL OR person_act IS NOT NULL
    OR (origin = 'api' AND lower(base) NOT IN ('staging', 'main'))))) NOT VALID;
