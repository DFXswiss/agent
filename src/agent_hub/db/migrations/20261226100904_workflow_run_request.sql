-- 20261226100904_workflow_run_request: a user's request to the hub to start or re-run a permitted GitHub workflow (ADR-1259)
-- requires: 20261226100903_github_mirror_run_branch
--
-- `workflow_run_request` is one start or one re-run a user asked the hub for, in person or through an own agent (a
-- local agent or the hosted orchestrator, `agent_hub.workflowruns`). A request is checked and stored `queued` at once;
-- the job `workflowruns.send` claims it (`claimed`, committed before the call to GitHub, so it is sent at most once),
-- sends it outside every transaction and ends it: `sent` (GitHub took it), `refused` with the reason (the target no
-- longer allows it, or GitHub refused it) or `unsettled` (the call may have reached GitHub; it is never sent again).
-- What became of the run is read from the kept runs (`hub.gh_workflow_run`), never written here.
--
-- Clear columns only: IDs, times, the repository, branch, number and head the hub keeps in the clear (ADR-1137), a
-- workflow's file name and codes. Additive: the previous hub code starts on this schema and ignores the table. The hub
-- deletes no row (rule E-66), and every update keeps the old values in `hub.row_history`.

CREATE TABLE hub.workflow_run_request (
  id               uuid        PRIMARY KEY,
  org_id           uuid        NOT NULL,
  repo             text        NOT NULL CHECK (repo ~ '^[a-z0-9-]{{1,39}}/[a-z0-9._-]{{1,100}}$'),
  action           text        NOT NULL CHECK (action IN ('start', 'rerun')),
  -- the workflow's file name below `.github/workflows/`
  workflow         text        NOT NULL CHECK (workflow ~ '^[A-Za-z0-9._-]{{1,100}}$'),
  branch           text        NOT NULL CHECK (octet_length(branch) BETWEEN 1 AND 255),
  -- the open pull request whose head branch it is; NULL for develop, staging and main
  number           integer     CHECK (number > 0),
  head_sha         text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  -- whether it takes the one heavy slot of its branch (every workflow but a light check)
  heavy            boolean     NOT NULL,
  -- of a re-run: the run, its attempt when it was asked and whether only its failed jobs run again
  run_id           bigint      CHECK (run_id > 0),
  run_attempt      integer     CHECK (run_attempt > 0),
  failed_only      boolean,
  -- of a start: the run GitHub's answer named; NULL when it named none
  made_run_id      bigint      CHECK (made_run_id > 0),
  actor_id         uuid        NOT NULL,
  -- the user's agent that asked; NULL for the user in person
  agent_id         uuid,
  -- the orchestrator that asked, as `orchestrator_lead` names a holder; both NULL for every other caller
  lead_agent       uuid,
  lead_name        text        CHECK (lead_name ~ '^[a-z][a-z0-9-]{{0,31}}$'),
  idempotency_key  text        NOT NULL CHECK (idempotency_key ~ '^[A-Za-z0-9_-]{{8,64}}$'),
  state            text        NOT NULL CHECK (state IN ('queued', 'claimed', 'sent', 'refused', 'unsettled')),
  reason           text        CHECK (reason ~ '^[a-z0-9_]{{1,40}}$'),
  created_at       timestamptz NOT NULL,
  claimed_at       timestamptz,
  ended_at         timestamptz,
  UNIQUE (org_id, actor_id, idempotency_key),
  CHECK ((action = 'rerun') = (run_id IS NOT NULL)),
  CHECK ((run_id IS NULL) = (run_attempt IS NULL)),
  CHECK ((run_id IS NULL) = (failed_only IS NULL)),
  CHECK (made_run_id IS NULL OR (action = 'start' AND state = 'sent')),
  CHECK (lead_agent IS NULL OR lead_name IS NOT NULL),
  CHECK ((state IN ('queued', 'claimed')) = (ended_at IS NULL)),
  CHECK (state = 'queued' OR state = 'refused' OR claimed_at IS NOT NULL),
  CHECK ((state IN ('refused', 'unsettled')) = (reason IS NOT NULL))
);
-- the requests the job sends, and the claims a stopped hub left behind
CREATE INDEX workflow_run_request_queued ON hub.workflow_run_request (created_at, id) WHERE state = 'queued';
CREATE INDEX workflow_run_request_claimed ON hub.workflow_run_request (claimed_at, id) WHERE state = 'claimed';
-- the requests of a branch that may hold its slot, newest first
CREATE INDEX workflow_run_request_branch ON hub.workflow_run_request (org_id, repo, branch, created_at DESC)
  WHERE state <> 'refused';
-- whether the hub started a run, with the inputs of its reviewed list
CREATE INDEX workflow_run_request_made ON hub.workflow_run_request (made_run_id) WHERE made_run_id IS NOT NULL;

CREATE TRIGGER workflow_run_request_history AFTER UPDATE OR DELETE ON hub.workflow_run_request
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

REVOKE ALL ON hub.workflow_run_request FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.workflow_run_request TO {writer};
