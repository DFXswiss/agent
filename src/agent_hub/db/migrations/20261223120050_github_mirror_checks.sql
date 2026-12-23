-- 20261223120050_github_mirror_checks: the mirror of check suites, check runs, statuses, workflow runs and jobs and the CI state of a head (ADR-2032 S4)
-- requires: 20261222201947_github_mirror
--
-- Work package S4 of ADR-2032 (`agent_hub.ghmirror`, docs/platform/github-request-inventory.md sections 4.1 and 8
-- "S4"). While the switch `github_mirror_checks_model` is on (beside `github_mirror`, `src/agent_hub/features.json`), the
-- job `ghmirror.project` also projects the stored deliveries `check_suite`, `check_run`, `status`, `workflow_run` and
-- `workflow_job` into the five fact tables below and derives the CI state of each head they touch (`gh_ci_head`); the
-- job `ghmirror.compare` compares them with `hub.core_check` and with the CI state of `hub.core_pull` and counts each
-- difference by cause. Nothing reads the mirror's answer yet.
--
-- The rows follow S3a's patterns (`20261222201947_github_mirror`): keyed by GitHub's identifier, never by a name; `seq`,
-- `as_of`, `written_at` and `source`; `fact_digest` without the order key, so a second hook's copy writes nothing and two
-- facts of one order key with different digests are a tie, kept as the larger digest with the reason `tie` in
-- `gh_sync_reason`. No text is a column: the output of a check run (title, summary, text), the description of a status
-- and the message of a commit stay in the stored delivery; a URL is no column either.
--
-- The order rules (`agent_hub.ghmirror.checks`), the status's rank being requested 0, pending and waiting 1, queued 2,
-- in_progress 3, completed 4:
-- - `gh_check_run`: the rank, then `as_of` (`completed_at`, else `started_at`): a run's rank never goes back, and a
--   re-run is a new run with a new ID;
-- - `gh_check_suite`: `as_of` (the suite's `updated_at`), then the rank: GitHub resets a suite to `queued` under its ID
--   on `rerequested`, so a later time wins over a higher rank;
-- - `gh_status`: one row per repository, commit and context, the status with the higher ID of GitHub wins;
-- - `gh_workflow_run`: one row per run ID and attempt (a re-run is a new attempt, the earlier attempt's row stays), the
--   rank, then `as_of` (`updated_at`);
-- - `gh_workflow_job`: the attempt, the rank, then `as_of` (`completed_at`, else `started_at`, else `created_at`; a job
--   names no `updated_at`).
--
-- `gh_ci_head` is derived, not projected: the CI state of one commit of one repository, computed again in the delivery's
-- transaction whenever a check run or a status of that commit is written or gets a reason, from the rows of that commit
-- alone (index (`repository_id`, `head_sha`)), with `agent_hub.pulls.derive.rollup`. `ci` counts the newest run of
-- each App and name (the highest run ID) and every status; `ci_all` counts every run, as `filter=all` lists them; the
-- comparison tells the two rules apart (cause `rule_all`). A check is joined to its pull requests by the head commit
-- (`gh_pull.head_sha`, cap 8: a fork's check names no pull request), a job by its run and head commit (cap 27).
--
-- All six are of the class `projection` (`agent_hub.storage.history`), rebuilt from `hub.github_delivery_raw` by the
-- projector itself (`agent_hub.ghmirror.rebuild`, which empties them too: the CI state of a head with the batch of runs
-- or statuses of that head, since every row of `gh_ci_head` was derived from at least one of them); nothing else deletes
-- a row. The constraints
-- of S3a's tables are widened to the new kinds of reasons, outcomes, positions, subjects and causes; every stored row
-- satisfies the narrower ones they replace. The hub's previous code never reads these tables.

CREATE TABLE hub.gh_check_suite (
  id             bigint      PRIMARY KEY CHECK (id > 0),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  head_sha       text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  -- null for a push to a fork's branch (cap 8)
  head_ref       text        CHECK (octet_length(head_ref) BETWEEN 1 AND 255),
  app_id         bigint      CHECK (app_id > 0),
  app_slug       text        CHECK (octet_length(app_slug) BETWEEN 1 AND 100),
  status         text        NOT NULL CHECK (status ~ '^[a-z_]{1,32}$'),
  conclusion     text        CHECK (conclusion ~ '^[a-z_]{1,32}$'),
  -- the numbers of the pull requests the payload names; empty for a fork's push, the join is by `head_sha`
  pull_numbers   integer[]   NOT NULL,
  runs_count     integer     CHECK (runs_count >= 0),
  created_at     timestamptz,
  fact_digest    bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq            bigint      CHECK (seq > 0),
  as_of          timestamptz NOT NULL,
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);
CREATE INDEX gh_check_suite_head ON hub.gh_check_suite (repository_id, head_sha);

CREATE TABLE hub.gh_check_run (
  id             bigint      PRIMARY KEY CHECK (id > 0),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  head_sha       text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  name           text        NOT NULL CHECK (octet_length(name) BETWEEN 1 AND 1024),
  suite_id       bigint      CHECK (suite_id > 0),
  app_id         bigint      CHECK (app_id > 0),
  app_slug       text        CHECK (octet_length(app_slug) BETWEEN 1 AND 100),
  status         text        NOT NULL CHECK (status ~ '^[a-z_]{1,32}$'),
  conclusion     text        CHECK (conclusion ~ '^[a-z_]{1,32}$'),
  started_at     timestamptz,
  completed_at   timestamptz,
  pull_numbers   integer[]   NOT NULL,
  -- the count of annotations the payload names (cap 11: the annotations themselves are a read by key of S6)
  annotations    integer     CHECK (annotations >= 0),
  fact_digest    bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq            bigint      CHECK (seq > 0),
  as_of          timestamptz NOT NULL,
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);
CREATE INDEX gh_check_run_head ON hub.gh_check_run (repository_id, head_sha);

CREATE TABLE hub.gh_status (
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  sha            text        NOT NULL CHECK (sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  context        text        NOT NULL CHECK (octet_length(context) BETWEEN 1 AND 1024),
  -- GitHub's ID of the newest status of the context, the order of the row
  id             bigint      NOT NULL CHECK (id > 0),
  state          text        NOT NULL CHECK (state IN ('pending', 'success', 'failure', 'error')),
  -- the account that sent the status as the delivery names it (`sender`), compared with the status's creator once a
  -- read of S6 holds that (plan section 11, F9)
  sender_id      bigint      CHECK (sender_id > 0),
  sender_login   text        CHECK (octet_length(sender_login) BETWEEN 1 AND 100),
  created_at     timestamptz,
  fact_digest    bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq            bigint      CHECK (seq > 0),
  as_of          timestamptz NOT NULL,
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL)),
  PRIMARY KEY (repository_id, sha, context)
);
-- a status ID names one status of one context: the comparison finds a status by it, the rebuild clears forward by it
CREATE UNIQUE INDEX gh_status_id ON hub.gh_status (id);

CREATE TABLE hub.gh_workflow_run (
  id                  bigint      NOT NULL CHECK (id > 0),
  attempt             integer     NOT NULL CHECK (attempt > 0),
  repository_id       bigint      NOT NULL CHECK (repository_id > 0),
  head_sha            text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  head_ref            text        CHECK (octet_length(head_ref) BETWEEN 1 AND 255),
  head_repository_id  bigint      CHECK (head_repository_id > 0),
  workflow_id         bigint      CHECK (workflow_id > 0),
  name                text        CHECK (octet_length(name) BETWEEN 1 AND 1024),
  -- the workflow's file in the repository (`.github/workflows/...`), a path and no content (E-67)
  workflow_file       text        CHECK (octet_length(workflow_file) BETWEEN 1 AND 1024),
  trigger_event       text        NOT NULL CHECK (trigger_event ~ '^[a-z][a-z0-9_]{0,63}$'),
  run_number          integer     CHECK (run_number > 0),
  check_suite_id      bigint      CHECK (check_suite_id > 0),
  status              text        NOT NULL CHECK (status ~ '^[a-z_]{1,32}$'),
  conclusion          text        CHECK (conclusion ~ '^[a-z_]{1,32}$'),
  pull_numbers        integer[]   NOT NULL,
  actor_login         text        CHECK (octet_length(actor_login) BETWEEN 1 AND 100),
  triggering_login    text        CHECK (octet_length(triggering_login) BETWEEN 1 AND 100),
  created_at          timestamptz,
  run_started_at      timestamptz,
  fact_digest         bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq                 bigint      CHECK (seq > 0),
  as_of               timestamptz NOT NULL,
  written_at          timestamptz NOT NULL,
  source              text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL)),
  PRIMARY KEY (id, attempt)
);
CREATE INDEX gh_workflow_run_head ON hub.gh_workflow_run (repository_id, head_sha);

CREATE TABLE hub.gh_workflow_job (
  id             bigint      PRIMARY KEY CHECK (id > 0),
  run_id         bigint      NOT NULL CHECK (run_id > 0),
  attempt        integer     NOT NULL CHECK (attempt > 0),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  head_sha       text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  head_ref       text        CHECK (octet_length(head_ref) BETWEEN 1 AND 255),
  name           text        NOT NULL CHECK (octet_length(name) BETWEEN 1 AND 1024),
  workflow_name  text        CHECK (octet_length(workflow_name) BETWEEN 1 AND 1024),
  -- the check run GitHub keeps for the job (the last segment of `check_run_url`)
  check_run_id   bigint      CHECK (check_run_id > 0),
  status         text        NOT NULL CHECK (status ~ '^[a-z_]{1,32}$'),
  conclusion     text        CHECK (conclusion ~ '^[a-z_]{1,32}$'),
  created_at     timestamptz,
  started_at     timestamptz,
  completed_at   timestamptz,
  fact_digest    bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq            bigint      CHECK (seq > 0),
  as_of          timestamptz NOT NULL,
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);
CREATE INDEX gh_workflow_job_run ON hub.gh_workflow_job (run_id, attempt);
CREATE INDEX gh_workflow_job_head ON hub.gh_workflow_job (repository_id, head_sha);

CREATE TABLE hub.gh_ci_head (
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  head_sha       text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  -- the rollup of the newest run of each App and name and of every status (`agent_hub.pulls.derive.rollup`)
  ci             text        NOT NULL CHECK (ci IN ('success', 'failure', 'pending', 'none')),
  ci_counts      jsonb       NOT NULL CHECK (jsonb_typeof(ci_counts) = 'object'),
  -- the rollup of every run and status, as `filter=all` lists the runs
  ci_all         text        NOT NULL CHECK (ci_all IN ('success', 'failure', 'pending', 'none')),
  runs           integer     NOT NULL CHECK (runs >= 0),
  statuses       integer     NOT NULL CHECK (statuses >= 0),
  -- the counted runs and statuses with an open reason in `gh_sync_reason`: the state is not current while above 0
  unsettled      integer     NOT NULL CHECK (unsettled >= 0),
  -- the newest `as_of` of the counted rows
  as_of          timestamptz NOT NULL,
  -- the delivery whose projection derived the row last, and its arrival
  seq            bigint      NOT NULL CHECK (seq > 0),
  written_at     timestamptz NOT NULL,
  PRIMARY KEY (repository_id, head_sha)
);

ALTER TABLE hub.gh_sync_reason DROP CONSTRAINT gh_sync_reason_kind_check;
ALTER TABLE hub.gh_sync_reason ADD CONSTRAINT gh_sync_reason_kind_check CHECK (kind IN ('delivery', 'repository', 'pull',
  'label', 'comment', 'check_suite', 'check_run', 'status', 'workflow_run', 'workflow_job'));
ALTER TABLE hub.gh_count DROP CONSTRAINT gh_count_outcome_check;
ALTER TABLE hub.gh_count ADD CONSTRAINT gh_count_outcome_check CHECK (outcome IN ('projected', 'skipped', 'failed',
  'unreadable', 'tie', 'pull', 'review', 'check', 'ci', 'answer'));
ALTER TABLE hub.gh_position DROP CONSTRAINT gh_position_name_check;
ALTER TABLE hub.gh_position ADD CONSTRAINT gh_position_name_check CHECK (name IN ('projector', 'compare_pull',
  'compare_review', 'compare_check', 'compare_ci'));
ALTER TABLE hub.gh_position DROP CONSTRAINT gh_position_clear_table_check;
ALTER TABLE hub.gh_position ADD CONSTRAINT gh_position_clear_table_check CHECK (clear_table IN ('gh_a38_review',
  'gh_comment', 'gh_label', 'gh_pull', 'gh_repo', 'gh_check_suite', 'gh_check_run', 'gh_status', 'gh_workflow_run',
  'gh_workflow_job'));
INSERT INTO hub.gh_position (name) VALUES ('compare_check'), ('compare_ci');
ALTER TABLE hub.gh_compare DROP CONSTRAINT gh_compare_subject_check;
ALTER TABLE hub.gh_compare ADD CONSTRAINT gh_compare_subject_check CHECK (subject IN ('pull', 'review', 'check', 'ci'));
ALTER TABLE hub.gh_compare DROP CONSTRAINT gh_compare_cause_check;
ALTER TABLE hub.gh_compare ADD CONSTRAINT gh_compare_cause_check CHECK (cause IN ('equal', 'repository_unknown',
  'not_projected', 'mirror_behind', 'core_behind', 'projection', 'ended', 'tie', 'rule_all'));

REVOKE ALL ON hub.gh_check_suite, hub.gh_check_run, hub.gh_status, hub.gh_workflow_run, hub.gh_workflow_job,
  hub.gh_ci_head FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_check_suite, hub.gh_check_run, hub.gh_status, hub.gh_workflow_run,
  hub.gh_workflow_job, hub.gh_ci_head TO {writer};
-- the projector's rebuild empties the tables of the class `projection` in batches before it replays the stored
-- deliveries (`agent_hub.ghmirror.rebuild`, `agent-hub ghmirror rebuild`); nothing else deletes a row of the mirror
GRANT DELETE ON hub.gh_check_suite, hub.gh_check_run, hub.gh_status, hub.gh_workflow_run, hub.gh_workflow_job,
  hub.gh_ci_head TO {writer};
