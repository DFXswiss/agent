-- 20261226132046_core_head_light: One stored CI entry per head of a core pull request, and the event of a workflow run (PR-2915)
-- requires: 20261223224127_github_mirror_owner
-- requires: 20261218204032_core_pull_changed_ci
-- requires: 20261218195431_core_pull_changed_own_status
--
-- `hub.core_head_light`: the commit status `agent/light-checks` the job `prflow.ci_status`
-- (`agent_hub.prflow.cistatus`) posted last on a head of a pull request of a core repository, one row per repository and
-- commit. The job compares what the entry should say with this row and posts only a difference, so a head costs one
-- GitHub request per change of its light checks. `workflows` are the light workflows the entry stands for, `number` the
-- pull request it was posted for, `run_id` the GitHub Actions run it links (null: the page of the pull request).
-- `state`, `description`, `target_url` and `posted_at` are null while no post succeeded; `tries`, `next_at` and
-- `failure` (a code, never a text of GitHub) say when a failed one is tried again. Codes, fixed words, GitHub numbers
-- and addresses only, no name of a person and no content (E-67).
--
-- The hub does not delete (E-66): the writer holds no DELETE and an overwritten row is kept by `hub.keep_row()`; a
-- failed post that changes only its retry keeps no version (bump columns). The job reads and writes by the primary key;
-- `core_head_light_running` serves its read of the heads left behind while their run was going.
--
-- `hub.gh_workflow_run.event`: GitHub's word for what started the run (`workflow_dispatch`, `pull_request`, ...). The
-- page of a pull request lists the runs the pull request started and never a dispatched one, so the job gives a head a
-- second entry only for the latter. Null for the runs mirrored before; it is outside the row's digest, so it decides no
-- tie between two deliveries.
--
-- `hub.core_pull_changed_by()` is replaced with the function of `20261218195431_core_pull_changed_own_status`,
-- unchanged except that the commit status `agent/light-checks` never moves `changed_at` either: the hub's own report of
-- the light checks is no change of the head. Its rights and triggers stay. No row is written.

CREATE TABLE hub.core_head_light (
  repo_id      uuid        NOT NULL REFERENCES hub.core_repo (id),
  head_sha     text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  org_id       uuid        NOT NULL,
  number       integer     NOT NULL CHECK (number > 0),
  workflows    text[]      NOT NULL CHECK (cardinality(workflows) BETWEEN 1 AND 64),
  state        text        CHECK (state IN ('pending', 'success', 'failure', 'error')),
  description  text        CHECK (char_length(description) BETWEEN 1 AND 140),
  target_url   text        CHECK (octet_length(target_url) BETWEEN 1 AND 1024),
  run_id       bigint      CHECK (run_id > 0),
  posted_at    timestamptz,
  tries        integer     NOT NULL DEFAULT 0 CHECK (tries >= 0),
  next_at      timestamptz,
  failure      text        CHECK (failure ~ '^[a-z0-9_:]{{1,64}}$'),
  PRIMARY KEY (repo_id, head_sha),
  CHECK (num_nulls(state, description, target_url, posted_at) IN (0, 4)),
  CHECK (run_id IS NULL OR state IS NOT NULL)
);

CREATE INDEX core_head_light_running ON hub.core_head_light (posted_at) WHERE state = 'pending' AND run_id IS NOT NULL;

CREATE TRIGGER core_head_light_history AFTER UPDATE OR DELETE ON hub.core_head_light
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,head_sha', '', '', '',
    'posted_at,tries,next_at,failure');

REVOKE ALL ON hub.core_head_light FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_head_light TO {writer};

ALTER TABLE hub.gh_workflow_run ADD COLUMN event text CHECK (event ~ '^[a-z_]{{1,64}}$');

CREATE OR REPLACE FUNCTION hub.core_pull_changed_by() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;  -- a restore writes `changed_at` as it was kept
  END IF;
  IF TG_TABLE_NAME = 'core_check' THEN
    IF NEW.kind = 'status' AND NEW.name IN ('agent/hub', 'agent/light-checks') THEN
      RETURN NULL;  -- the hub's own words are no change of the head they explain
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.status, NEW.conclusion) IS NOT DISTINCT FROM (OLD.status, OLD.conclusion) THEN
      RETURN NULL;
    END IF;
    UPDATE hub.core_pull SET changed_at = NEW.read_at
      WHERE repo_id = NEW.repo_id AND head_sha = NEW.head_sha AND (changed_at IS NULL OR changed_at < NEW.read_at);
    RETURN NULL;
  END IF;
  IF TG_OP = 'UPDATE' AND (NEW.run, NEW.head_sha, NEW.result, NEW.defects)
      IS NOT DISTINCT FROM (OLD.run, OLD.head_sha, OLD.result, OLD.defects) THEN
    RETURN NULL;
  END IF;
  UPDATE hub.core_pull SET changed_at = NEW.read_at
    WHERE repo_id = NEW.repo_id AND number = NEW.number AND (changed_at IS NULL OR changed_at < NEW.read_at);
  RETURN NULL;
END
$$;
