-- 20261219132049_wg_merge_constraints: the hub keeps every workgroup's merge constraints in the clear, published by holders of the workgroup key (ADR-1316 D-7)
-- requires: 20261219035921_merge_request_enqueued
--
-- The merge constraints of a workgroup - its merge criteria, separate duties and protected branches - live in the
-- `settings.workgroup` events of the workgroup scope, sealed with the workgroup key the hub never holds. The hub's own
-- merges (ADR-1660) apply them all the same (ADR-1316 D-7 as amended on 2026-12-19): a holder of the workgroup key, a
-- person with `wg:write` (never a device: a device coordinates nothing, KONZEPT E-88), publishes them in the clear
-- together with the `scope_seq` and the ID of the settings event they mirror (`agent_hub.mergepolicy.constraints`); a
-- workgroup no person published has no row and keeps the device's way. The hub keeps them
-- only while that event is the newest settings event of the scope it holds; a workgroup without any settings event
-- has `scope_seq` 0 and no event, and the defaults of the settings.
--
-- `wg_merge_constraints` is one row per workgroup: the constraints, the mirrored event and who published them when
-- (`published_kind` `user`, `published_by` the person's ID). Only the author of the settings event (a person) sets
-- the row of its event; another person only confirms it. A publication of other constraints for the same event disputes the row (`disputed_at`): the hub refuses the
-- workgroup's merges until the next settings event is published. A newer publication overwrites the row, and every
-- update keeps the old values in `hub.row_history`; the row is never deleted (rule E-66). Additive: the previous hub
-- code starts on this schema and ignores the table.

CREATE TABLE hub.wg_merge_constraints (
  wg_id               uuid        PRIMARY KEY,
  org_id              uuid        NOT NULL,
  scope_seq           bigint      NOT NULL CHECK (scope_seq >= 0),
  event_id            uuid,
  passed_verdicts     integer     NOT NULL CHECK (passed_verdicts >= 0),
  verdict_profile     text        NOT NULL CHECK (verdict_profile ~ '^[a-z][a-z0-9_-]{{0,39}}$'),
  checks_green        boolean     NOT NULL,
  github_approvals    integer     NOT NULL CHECK (github_approvals >= 0),
  separate_duties     boolean     NOT NULL,
  protected_branches  text[]      NOT NULL CHECK (cardinality(protected_branches) <= 100),
  published_kind      text        NOT NULL CHECK (published_kind = 'user'),
  published_by        uuid        NOT NULL,
  published_at        timestamptz NOT NULL,
  disputed_at         timestamptz,
  CHECK ((scope_seq = 0) = (event_id IS NULL))
);

CREATE TRIGGER wg_merge_constraints_history AFTER UPDATE OR DELETE ON hub.wg_merge_constraints
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id', '', '', '');

REVOKE ALL ON hub.wg_merge_constraints FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.wg_merge_constraints TO {writer};
