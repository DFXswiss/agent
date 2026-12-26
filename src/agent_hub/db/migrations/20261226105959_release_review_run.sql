-- 20261226105959_release_review_run: the release and security review of a release pull request a person started, one task per kind and head
-- requires: 20261223201500_pull_record_release
--
-- `release_review_run` binds one ordinary task to one review a person started from the page of an open release pull
-- request `staging` -> `main` (`agent_hub.release.review_runs`, docs/platform/pull-request-records.md, "How a release is
-- recorded"). It is not `release_review`, the GitHub approval a release approval orders (ADR-1821 section 7).
--
-- - `number`, `type`, `base`, `base_sha`, `head_sha`: what the review is of, as the hub kept it at the click.
-- - `from_sha`: where the reviewed range starts; the base for a release review and for a first security review, else the
--   head of the finished security review `builds_on` (its task).
-- - `person_id`: who started it.
-- - `state`: `running`, `passed` or `failed` with the release record `record_id` of its main session and its count of
--   `findings`, or `ended` with a `reason` when a person started a new review in the place of an unfinished one. That a
--   running review is unfinished is no state: the hub reads it from its task.
-- - `closing`: the task of a replaced review still has to be closed and its sessions stopped. The request that replaced
--   it sets it with the end, and the hub closes the task right after the answer (`agent_hub.release.review_close`);
--   the mark is what a restart in between leaves for the job `release.review_close`.
--
-- At most one review of a kind runs per head (`release_review_running`); a failed one may be followed by another at the
-- same head, and the newest decides.
--
-- `pull_record_release` allowed one release record of a type per head, so the second review after a failed one had no
-- place for its own. It now names the task as well: one release record of a type per head and task, and a task has at
-- most one review. Every existing row fits. No index beside the old one could do this: the old one itself forbids the
-- second record.
--
-- The previous hub code neither reads nor writes the table. Its insert of a release record names the four columns of the
-- old index as its conflict target, which no unique index has any more: during a rollout, and after going back to it,
-- that insert fails, the registration of that `github.comment` is rolled back, and the session's device repeats it.
-- Nothing is stored and nothing is posted. Every other record and every read works as before.
--
-- The hub deletes no row (rule E-66).

CREATE TABLE hub.release_review_run (
  task_id     uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  repo_id     uuid        NOT NULL REFERENCES hub.core_repo (id),
  number      integer     NOT NULL CHECK (number > 0),
  type        text        NOT NULL CHECK (type IN ('release_review', 'security_review')),
  base        text        NOT NULL CHECK (octet_length(base) BETWEEN 1 AND 255),
  base_sha    text        NOT NULL CHECK (base_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  head_sha    text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  from_sha    text        NOT NULL CHECK (from_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  builds_on   uuid,
  person_id   uuid        NOT NULL,
  state       text        NOT NULL CHECK (state IN ('running', 'passed', 'failed', 'ended')),
  reason      text        CHECK (reason ~ '^[a-z_]{{1,40}}$'),
  findings    smallint    CHECK (findings BETWEEN 0 AND 1000),
  record_id   uuid        UNIQUE REFERENCES hub.pull_record (id),
  closing     boolean     NOT NULL DEFAULT false,
  created_at  timestamptz NOT NULL,
  updated_at  timestamptz NOT NULL,
  CHECK (NOT closing OR state = 'ended'),
  CHECK ((state = 'ended') = (reason IS NOT NULL)),
  CHECK ((state IN ('passed', 'failed')) = (record_id IS NOT NULL) AND (record_id IS NULL) = (findings IS NULL)),
  CHECK (state <> 'passed' OR findings = 0),
  CHECK (builds_on IS NULL OR type = 'security_review')
);
-- the double click, the second person and the reload: one running review of a kind per head
CREATE UNIQUE INDEX release_review_running ON hub.release_review_run (repo_id, number, head_sha, type)
  WHERE state = 'running';
-- the newest reviews of a kind of a pull request, at its head and before it
CREATE INDEX release_review_run_newest ON hub.release_review_run (repo_id, number, type, created_at DESC, task_id DESC);
-- the replaced reviews whose task is still to be closed: nearly always none
CREATE INDEX release_review_run_closing ON hub.release_review_run (updated_at, task_id) WHERE closing;

CREATE TRIGGER release_review_run_history AFTER UPDATE OR DELETE ON hub.release_review_run
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'task_id', '', '', '');

REVOKE ALL ON hub.release_review_run FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.release_review_run TO {writer};

DROP INDEX hub.pull_record_release;
CREATE UNIQUE INDEX pull_record_release ON hub.pull_record (repo_id, number, head_sha, release_type, task_id)
  WHERE kind = 'release';
