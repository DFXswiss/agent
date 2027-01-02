-- 20261231205000_core_base_move: Every move of a branch of a core repository counts forward (ADR-3826, fourth amendment)
-- requires: 20261214110324_core_pulls
--
-- `hub.core_base_move`: one row per branch of a core repository that moved since this migration, whether the hub lists
-- the branch or not, with the number of its newest move in `moved` (`agent_hub.pulls.moves`). The numbers count up over
-- all branches of a repository, given under the lock of its heads (`agent_hub.pulls.locks`), so a later move always has
-- the larger one and a branch that comes back to an earlier head has moved all the same. A read notes the largest
-- number before it asks GitHub and takes the merge state for the base's tip only while the base has none above it.
-- `moved_at` is the hub's time of that move.
--
-- A branch without a row has not moved since this migration: no row is written here. The hub does not delete (E-66):
-- the writer holds no DELETE, and both columns only say how often a branch moved, so a change of them keeps no version
-- (bump columns). `core_base_move_newest` serves the largest number of a repository.
--
-- `repo_id` gets its foreign key in 20270102001000_core_base_move_repo: it locks `core_repo`, and this migration runs
-- before the step that takes all tables of its release together (20270101060100_release_tables_lock_order).

CREATE TABLE hub.core_base_move (
  repo_id   uuid        NOT NULL,
  name      text        NOT NULL CHECK (octet_length(name) BETWEEN 1 AND 255),
  org_id    uuid        NOT NULL,
  moved     bigint      NOT NULL CHECK (moved > 0),
  moved_at  timestamptz NOT NULL,
  PRIMARY KEY (repo_id, name)
);

CREATE INDEX core_base_move_newest ON hub.core_base_move (repo_id, moved);

CREATE TRIGGER core_base_move_history AFTER UPDATE OR DELETE ON hub.core_base_move
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,name', '', '', '', 'moved,moved_at');

REVOKE ALL ON hub.core_base_move FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_base_move TO {writer};
