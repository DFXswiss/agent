-- 20261223164829_github_mirror_checks: the mirror of a head's check runs, commit statuses and workflow runs (ADR-2032 S4)
-- requires: 20261222201947_github_mirror
--
-- Work package S4 of ADR-2032 (`agent_hub.ghmirror`, docs/platform/github-request-inventory.md sections 4.1 and 8
-- "S4"). While the switch `github_mirror_checks_model` is on (beside `github_mirror`, `src/agent_hub/features.json`), the
-- job `ghmirror.project` also projects the stored deliveries `check_run`, `status` and `workflow_run` into the three
-- tables below; a consumer on the hub reads them only through `agent_hub.ghmirror.ci.head_checks`, which answers
-- `unknown` while the data is missing or not current.
--
-- The columns are those the hub's readers of today read of a head's checks (the pull reader's rollup and
-- `hub.core_check`, the merge facts' check lists, the rules `checks`, `light`, `gate` and `policy` of
-- `agent_hub.automerge`, `GET /v1/device/core-pulls/...` `ci`), nothing else. The rows follow S3a's patterns
-- (`20261222201947_github_mirror`): keyed by GitHub's identifier, `seq`, `as_of`, `written_at` and `source`; a check
-- run and a workflow run carry `fact_digest` without the order key, so a second hook's copy writes nothing and two facts
-- of one order key with different digests are a tie, kept as the larger digest with the reason `tie`. No text is a
-- column.
--
-- The order rules (`agent_hub.ghmirror.checks`), the rank of a status being requested 0, pending and waiting 1, queued 2,
-- in_progress 3, completed 4:
-- - `gh_check_run`: the rank, then `as_of` (`completed_at`, else `started_at`, else its suite's `updated_at`); a re-run
--   is a new run with a new ID;
-- - `gh_status`: one row per status; GitHub gives every new status a new ID and never changes one, so a row is written
--   once and the newest status of a context is the one with the highest ID;
-- - `gh_workflow_run`: one row per run and attempt, so the check suite and workflow file of every attempt stay; within a
--   row the rank, then `as_of` (`updated_at`); a consumer reads each run at its newest attempt, as GitHub's list of a
--   commit's runs shows it.
--
-- All three are of the class `projection` (`agent_hub.storage.history`), rebuilt from `hub.github_delivery_raw` by the
-- projector itself (`agent_hub.ghmirror.rebuild`, which empties them too); nothing else deletes a row. The kinds of
-- `gh_sync_reason` and the tables a rebuild clears are widened to S4's; every stored row satisfies the narrower
-- constraints they replace. The hub's previous code never reads these tables.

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
  fact_digest    bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq            bigint      CHECK (seq > 0),
  as_of          timestamptz NOT NULL,
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);
-- a commit's runs newest first: the consumer's read stops after its bound (`agent_hub.ghmirror.ci.MAX_ROWS`)
CREATE INDEX gh_check_run_head ON hub.gh_check_run (repository_id, head_sha, id);

CREATE TABLE hub.gh_status (
  id             bigint      PRIMARY KEY CHECK (id > 0),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  sha            text        NOT NULL CHECK (sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  context        text        NOT NULL CHECK (octet_length(context) BETWEEN 1 AND 1024),
  state          text        NOT NULL CHECK (state IN ('pending', 'success', 'failure', 'error')),
  -- the account that posted the status (the delivery's `sender`, GitHub's `creator` of the status)
  creator_login  text        CHECK (octet_length(creator_login) BETWEEN 1 AND 100),
  seq            bigint      CHECK (seq > 0),
  as_of          timestamptz NOT NULL,
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);
CREATE INDEX gh_status_sha ON hub.gh_status (repository_id, sha, id);

CREATE TABLE hub.gh_workflow_run (
  id              bigint      NOT NULL CHECK (id > 0),
  repository_id   bigint      NOT NULL CHECK (repository_id > 0),
  head_sha        text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  attempt         integer     NOT NULL CHECK (attempt > 0),
  -- the workflow's file in the repository (`.github/workflows/...`), a path and no content (E-67)
  workflow_file   text        CHECK (octet_length(workflow_file) BETWEEN 1 AND 1024),
  check_suite_id  bigint      CHECK (check_suite_id > 0),
  status          text        NOT NULL CHECK (status ~ '^[a-z_]{1,32}$'),
  conclusion      text        CHECK (conclusion ~ '^[a-z_]{1,32}$'),
  -- the numbers of the pull requests the run names (empty for a fork's run): a run linked only to others is not one's
  linked_numbers  integer[]   NOT NULL,
  created_at      timestamptz,
  fact_digest     bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq             bigint      CHECK (seq > 0),
  as_of           timestamptz NOT NULL,
  written_at      timestamptz NOT NULL,
  source          text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL)),
  PRIMARY KEY (id, attempt)
);
-- a commit's runs newest first, each run's attempts newest first (`agent_hub.ghmirror.ci.WORKFLOW_RUNS`)
CREATE INDEX gh_workflow_run_head ON hub.gh_workflow_run (repository_id, head_sha, id, attempt);
-- the workflow run of a check run's suite, of whichever attempt it was, its newest row first (`agent_hub.ghmirror.ci.RUNS`;
-- a suite belongs to one commit)
CREATE INDEX gh_workflow_run_suite ON hub.gh_workflow_run (repository_id, check_suite_id, id, attempt);

-- the commit a reason of a delivery of S4's events names where its payload names one, also when its object ID cannot be
-- read (`agent_hub.ghmirror.store.Subject.head_sha`): the reason makes that commit `unknown` for a consumer
-- (`agent_hub.ghmirror.ci.UNHELD`); NULL for every other reason, also every row of S3a
ALTER TABLE hub.gh_sync_reason ADD COLUMN head_sha text CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
-- the reasons that keep a commit `unknown`, the predicate written as `agent_hub.ghmirror.ci.UNHELD` writes it
CREATE INDEX gh_sync_reason_head ON hub.gh_sync_reason (repository_id, head_sha)
  WHERE head_sha IS NOT NULL AND (closed_at IS NULL OR kind = 'delivery');
ALTER TABLE hub.gh_sync_reason DROP CONSTRAINT gh_sync_reason_kind_check;
ALTER TABLE hub.gh_sync_reason ADD CONSTRAINT gh_sync_reason_kind_check CHECK (kind IN ('delivery', 'repository', 'pull',
  'label', 'comment', 'check_run', 'status', 'workflow_run'));
-- from which `seq` the projector took S4's events with the switch on without a gap (0: from the first stored
-- delivery), and the last `seq` it took with the switch on (`agent_hub.ghmirror.projector.ADVANCE_CHECKS`); NULL until
-- the switch is on, so the deliveries stored before count as not projected until a rebuild with the switch on
ALTER TABLE hub.gh_position ADD COLUMN checks_since bigint CHECK (checks_since >= 0);
ALTER TABLE hub.gh_position ADD COLUMN checks_through bigint CHECK (checks_through > 0);
-- whether the last rebuild's clearing emptied S4's tables (it does so only with the switch on, `rebuild.CLEARED`): a
-- replay from position 0 starts the range at 0 only with this mark; true before any rebuild, when position 0 means that
-- the projector has taken no delivery yet
ALTER TABLE hub.gh_position ADD COLUMN checks_cleared boolean NOT NULL DEFAULT true;
-- the rebuilds the projector started (`rebuild.START` adds one): a consumer that reads a commit's rows in several
-- statements reads it before and after them and answers `unknown` when a rebuild started in between
-- (`agent_hub.ghmirror.ci.AGAIN`)
ALTER TABLE hub.gh_position ADD COLUMN checks_rebuilds bigint NOT NULL DEFAULT 0 CHECK (checks_rebuilds >= 0);
ALTER TABLE hub.gh_position DROP CONSTRAINT gh_position_clear_table_check;
ALTER TABLE hub.gh_position ADD CONSTRAINT gh_position_clear_table_check CHECK (clear_table IN ('gh_a38_review',
  'gh_comment', 'gh_label', 'gh_pull', 'gh_repo', 'gh_check_run', 'gh_status', 'gh_workflow_run'));

REVOKE ALL ON hub.gh_check_run, hub.gh_status, hub.gh_workflow_run FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_check_run, hub.gh_workflow_run TO {writer};
-- a status is written once (`INSERT ... ON CONFLICT DO NOTHING`): a newer status has a new ID, so no row is updated
GRANT SELECT, INSERT ON hub.gh_status TO {writer};
-- the projector's rebuild empties the tables of the class `projection` in batches before it replays the stored
-- deliveries (`agent_hub.ghmirror.rebuild`, `agent-hub ghmirror rebuild`); nothing else deletes a row of the mirror
GRANT DELETE ON hub.gh_check_run, hub.gh_status, hub.gh_workflow_run TO {writer};
