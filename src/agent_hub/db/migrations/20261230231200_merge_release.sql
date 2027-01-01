-- 20261230231200_merge_release: an admin releases one pull request or one task to merge after Review 1 (ADR-1153)
-- requires: 20261228161500_org_merge_owner
--
-- `hub.core_pull_merge_release` releases one core pull request, `hub.task_merge_release` one task with every pull request
-- of it: while `released`, the hub merges after a clean Review 1 of the head and Review 2 follows the merge, as the rule
-- `review1` of `hub.core_merge_rule` says it for a repository and base (`agent_hub.automerge.mergereleases`). Without a
-- row, and with `released` false, the next level decides. An admin's change overwrites the row, `set_by` and `set_at`
-- name it, and the trigger keeps the old one in `hub.row_history` (rule E-66). The hub deletes no row.
--
-- The check of `hub.audit_read_wait` admits the audit rows of both from 20261231233800_merge_after_stored on.
--
-- Additive: the previous hub code neither reads nor writes the tables.

CREATE TABLE hub.core_pull_merge_release (
  repo_id   uuid        NOT NULL,
  number    integer     NOT NULL CHECK (number > 0),
  org_id    uuid        NOT NULL,
  released  boolean     NOT NULL,
  set_by    uuid        NOT NULL,
  set_at    timestamptz NOT NULL,
  PRIMARY KEY (repo_id, number)
);

CREATE TRIGGER core_pull_merge_release_history AFTER UPDATE OR DELETE ON hub.core_pull_merge_release
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '');

CREATE TABLE hub.task_merge_release (
  task_id   uuid        PRIMARY KEY,
  org_id    uuid        NOT NULL,
  released  boolean     NOT NULL,
  set_by    uuid        NOT NULL,
  set_at    timestamptz NOT NULL
);

CREATE TRIGGER task_merge_release_history AFTER UPDATE OR DELETE ON hub.task_merge_release
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'task_id', '', '', '');

REVOKE ALL ON hub.core_pull_merge_release, hub.task_merge_release FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_merge_release, hub.task_merge_release TO {writer};
