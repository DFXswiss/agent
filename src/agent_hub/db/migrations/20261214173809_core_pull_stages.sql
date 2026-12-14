-- 20261214173809_core_pull_stages: The stages of a merged core pull request and the pull request that reverted it (TASK-GLANCE).
-- requires: 20261214110324_core_pulls
--
-- The task at a glance (contracts/changes/TASK-GLANCE.md, `agent_hub.glance`) shows for a merged pull request of a core
-- repository whether its change is contained in each later branch of its repository's release flow. The hub's job
-- `glance.stages` checks it with the hub's read-only GitHub App and keeps the result here; the read route only reads it.
--
-- `core_pull_stage`: one current row per merged pull request and later branch of the flow (the base branch is reached
-- by the merge itself and has no row). Its state is `reached` (`via` `ancestor`: GitHub's comparison names the change's
-- commit contained in the branch; `release_pull`: a squash- or rebase-merged release pull request whose head contained
-- it carried it, `release_number`), `outstanding` (checked, not contained) or `unknown` with its `reason`. `merge_sha`
-- is the pull request's merge commit, `carrier_sha` the commit that carries the change on this branch, `branch_sha` the
-- branch head the check saw; a re-check that changes only its time and the head it saw keeps no version (bump columns).
-- `core_pull_revert`: append-only, one row per pull request and the merged pull request whose title is GitHub's revert
-- title of it (`Revert "<title>"`), merged after it into the same base.
--
-- The hub does not delete (E-66): no DELETE grant; every overwritten stage row is copied by `hub.keep_row()`
-- (`agent_hub.storage.history`). Row IDs are UUIDv7; every row names its organization.
--
-- Two indexes serve the read of a task's pull requests in one indexed query: the links of a task (`core_pull_task` by
-- task) and the title rule of ADR-1137 section 6 (`core_pull` by the title's first eleven characters, `<8 hex> - `).

CREATE TABLE hub.core_pull_stage (
  id              uuid        PRIMARY KEY,
  org_id          uuid        NOT NULL,
  repo_id         uuid        NOT NULL REFERENCES hub.core_repo (id),
  number          integer     NOT NULL CHECK (number > 0),
  branch          text        NOT NULL CHECK (octet_length(branch) BETWEEN 1 AND 255),
  state           text        NOT NULL CHECK (state IN ('reached', 'outstanding', 'unknown')),
  via             text        CHECK (via IN ('ancestor', 'release_pull')),
  reached_at      timestamptz,
  reason          text        CHECK (reason IN ('compare_failed', 'merge_commit_unknown', 'history_rewritten',
                                                'carrier_unknown', 'not_installed', 'forbidden')),
  release_number  integer     CHECK (release_number > 0),
  merge_sha       text        CHECK (merge_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  carrier_sha     text        CHECK (carrier_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  branch_sha      text        CHECK (branch_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  checked_at      timestamptz NOT NULL,
  CHECK ((state = 'reached') = (via IS NOT NULL)),
  CHECK ((state = 'reached') = (reached_at IS NOT NULL)),
  CHECK ((state = 'reached') = (carrier_sha IS NOT NULL)),
  CHECK ((state = 'unknown') = (reason IS NOT NULL)),
  CHECK (via IS DISTINCT FROM 'release_pull' OR release_number IS NOT NULL),
  UNIQUE (repo_id, number, branch)
);

-- the stages still to check again (the job's due list)
CREATE INDEX core_pull_stage_open ON hub.core_pull_stage (checked_at) WHERE state <> 'reached';

CREATE TABLE hub.core_pull_revert (
  id         uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  repo_id    uuid        NOT NULL REFERENCES hub.core_repo (id),
  number     integer     NOT NULL CHECK (number > 0),
  by_number  integer     NOT NULL CHECK (by_number > 0),
  found_at   timestamptz NOT NULL,
  CHECK (by_number <> number),
  UNIQUE (repo_id, number, by_number)
);

CREATE INDEX core_pull_revert_by ON hub.core_pull_revert (repo_id, by_number);

-- the pull requests a task is linked to, and the title rule of ADR-1137 section 6
CREATE INDEX core_pull_task_task ON hub.core_pull_task (task_id, at DESC);
CREATE INDEX core_pull_title_prefix ON hub.core_pull (org_id, left(title, 11));
-- the merged pull requests of a repository (the job's due list and the revert match)
CREATE INDEX core_pull_merged ON hub.core_pull (repo_id, merged_at) WHERE state = 'merged';

REVOKE ALL ON hub.core_pull_stage, hub.core_pull_revert FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_stage TO {writer};
GRANT SELECT, INSERT ON hub.core_pull_revert TO {writer};

CREATE TRIGGER core_pull_stage_history AFTER UPDATE OR DELETE ON hub.core_pull_stage
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'checked_at,branch_sha');

CREATE TRIGGER core_pull_revert_no_change BEFORE UPDATE OR DELETE ON hub.core_pull_revert
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER core_pull_revert_no_truncate BEFORE TRUNCATE ON hub.core_pull_revert
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.core_pull_revert ENABLE ALWAYS TRIGGER core_pull_revert_no_change;
ALTER TABLE hub.core_pull_revert ENABLE ALWAYS TRIGGER core_pull_revert_no_truncate;
