-- 20261218190121_merge_managers: the merge managers of an organization, who alone set merge grants and freeze merges (ADR-1660 amendment of 2026-12-18)
-- requires: 20261218170000_merge_requests
--
-- `merge_manager` names a person of an organization who sets and revokes merge grants and freezes and thaws the
-- organization's merges (ADR-1660, owner decision of 2026-12-18: a dedicated right, not every admin). An admin of the
-- organization appoints and ends a manager, never a session (`agent_hub.merging.managers`). At most one live row per
-- organization and person (`merge_manager_live`); a manager is ended, never deleted (rule E-66), and every update keeps
-- the old values in `hub.row_history`. Ending a manager ends no grant the manager set. Additive: the previous hub code
-- starts on this schema and ignores the table.

CREATE TABLE hub.merge_manager (
  id         uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  person_id  uuid        NOT NULL,
  set_by     uuid        NOT NULL,
  set_at     timestamptz NOT NULL,
  ended_by   uuid,
  ended_at   timestamptz,
  CHECK ((ended_by IS NULL) = (ended_at IS NULL))
);
CREATE UNIQUE INDEX merge_manager_live ON hub.merge_manager (org_id, person_id) WHERE ended_at IS NULL;
CREATE INDEX merge_manager_org ON hub.merge_manager (org_id, set_at DESC, id DESC);

CREATE TRIGGER merge_manager_history AFTER UPDATE OR DELETE ON hub.merge_manager
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

REVOKE ALL ON hub.merge_manager FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.merge_manager TO {writer};
