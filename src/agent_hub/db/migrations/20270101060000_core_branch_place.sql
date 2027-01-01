-- 20270101060000_core_branch_place: whether a branch is in a core repository, from the delivered pushes (HOT-33)
--
-- The hub chooses the account that writes a branch and says whether the branch is in the repository or in a fork
-- (`agent_hub.pulls.device_writer`). The writes of its own tasks (`core_head_write`) prove that a branch was there once,
-- not that it still is: a branch deleted since, whose name only a fork uses now, would count forever. One row per
-- branch of a listed core repository that was pushed or deleted since this migration, written by the hand-off of the
-- delivery (`agent_hub.pulls.handoff`): `present` false after a deletion, `at` the hub's time of the delivery and
-- `pushed_at` GitHub's time of the push, null where the delivery names none. Additive; the hub of before reads nothing
-- of it.

CREATE TABLE hub.core_branch_place (
  repo_id    uuid        NOT NULL REFERENCES hub.core_repo (id),
  name       text        NOT NULL CHECK (octet_length(name) BETWEEN 1 AND 255),
  org_id     uuid        NOT NULL,
  present    boolean     NOT NULL,
  at         timestamptz NOT NULL,
  pushed_at  timestamptz,
  PRIMARY KEY (repo_id, name)
);

CREATE TRIGGER core_branch_place_history AFTER UPDATE OR DELETE ON hub.core_branch_place
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,name', '', '', '', 'at,pushed_at');

REVOKE ALL ON hub.core_branch_place FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_branch_place TO {writer};
