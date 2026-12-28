-- 20261228095911_core_run_check: The check runs that show a dispatched run on the page of a pull request (ADR-3794)
-- requires: 20261226132046_core_head_light
-- requires: 20261226095416_github_mirror_run_origin
--
-- `hub.core_run_check`: the check run of the App `dfx-agent` with which the job `prflow.run_checks`
-- (`agent_hub.prflow.runchecks`) shows a workflow run started by `workflow_dispatch` on the head of an open pull request
-- of a core repository, one row per repository and run. `attempt` is the attempt it shows, `name` its name on GitHub,
-- `check_run_id` GitHub's ID of it (null while none is known), `state` and `conclusion` what was sent last (null while no
-- write may have reached GitHub). `ask_at` is when GitHub is asked for the real state of a run whose end never arrived,
-- `asks` how often that happened; `tries`, `next_at` and `failure` (a code, never a text of GitHub) say when a failed
-- write is tried again. Codes, GitHub numbers and the name of a workflow only (E-67).
--
-- The hub does not delete (E-66): the writer holds no DELETE and an overwritten row is kept by `hub.keep_row()`; a change
-- of the retry or of the next question alone keeps no version (bump columns). `core_run_check_open` serves the read of
-- the check runs that still say a run goes, `core_run_check_head` the entries of one commit.
--
-- `hub.core_head_light` keeps in `form` whether the entry of the light checks on a head is a commit status, as every row
-- before this migration, or a check run, and in `check_run_id` GitHub's ID of the latter.
--
-- `hub.gh_workflow_run.workflow_name` is the workflow's name as GitHub shows it, which every `workflow_run` delivery
-- carries (`agent_hub.ghmirror.checks`); a row written before keeps it null until a newer delivery or a rebuild of the
-- mirror, and the name of the workflow's file stands in for it. No row is written.

CREATE TABLE hub.core_run_check (
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  run_id        bigint      NOT NULL CHECK (run_id > 0),
  org_id        uuid        NOT NULL,
  head_sha      text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  attempt       integer     NOT NULL CHECK (attempt > 0),
  name          text        NOT NULL CHECK (octet_length(name) BETWEEN 1 AND 1024),
  check_run_id  bigint      CHECK (check_run_id > 0),
  state         text        CHECK (state IN ('in_progress', 'completed')),
  conclusion    text        CHECK (conclusion ~ '^[a-z_]{{1,32}}$'),
  posted_at     timestamptz,
  ask_at        timestamptz,
  asks          integer     NOT NULL DEFAULT 0 CHECK (asks >= 0),
  tries         integer     NOT NULL DEFAULT 0 CHECK (tries >= 0),
  next_at       timestamptz,
  failure       text        CHECK (failure ~ '^[a-z0-9_:]{{1,64}}$'),
  PRIMARY KEY (repo_id, run_id),
  CHECK ((state IS NOT DISTINCT FROM 'completed') = (conclusion IS NOT NULL)),
  CHECK ((state IS NULL) = (posted_at IS NULL))
);

CREATE INDEX core_run_check_open ON hub.core_run_check (posted_at) WHERE state = 'in_progress';
CREATE INDEX core_run_check_head ON hub.core_run_check (repo_id, head_sha, name, check_run_id);

CREATE TRIGGER core_run_check_history AFTER UPDATE OR DELETE ON hub.core_run_check
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,run_id', '', '', '',
    'posted_at,ask_at,asks,tries,next_at,failure');

REVOKE ALL ON hub.core_run_check FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_run_check TO {writer};

ALTER TABLE hub.core_head_light
  ADD COLUMN form text NOT NULL DEFAULT 'status' CHECK (form IN ('status', 'check_run')),
  ADD COLUMN check_run_id bigint CHECK (check_run_id > 0);

ALTER TABLE hub.gh_workflow_run
  ADD COLUMN workflow_name text CHECK (octet_length(workflow_name) BETWEEN 1 AND 1024);
