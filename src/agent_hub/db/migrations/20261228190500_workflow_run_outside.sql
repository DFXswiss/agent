-- 20261228190500_workflow_run_outside: an admin's re-run of a workflow run in a repository the hub does not coordinate but its installation reaches (ADR-3800)
-- requires: 20261226100904_workflow_run_request
--
-- `workflow_run_outside` is one re-run an admin of the organization asked for in a repository outside the list the hub
-- coordinates (`agent_hub.workflowruns.outside`). The hub may never have seen that run, so its workflow, branch, commit
-- and attempt are NULL where the mirror of the deliveries holds none; GitHub judges the run. The states and the job
-- that sends it are those of `workflow_run_request`.
--
-- It is a table of its own because only the user who asked and the admins read such a request: it names a repository, a
-- branch and a commit no other member learns of. The previous hub code shows every row of `workflow_run_request` to
-- every member and takes every queued one, and it does not know this rule. When it serves again after a rollback it
-- never names this table, so it neither shows nor sends such a request; the newer code ends what waited `expired`.
--
-- Clear columns only: IDs, times, the names a request carries and codes. Additive: no existing table changes. The hub
-- deletes no row (rule E-66), and every update keeps the old values in `hub.row_history`.

CREATE TABLE hub.workflow_run_outside (
  id               uuid        PRIMARY KEY,
  org_id           uuid        NOT NULL,
  repo             text        NOT NULL CHECK (repo ~ '^[a-z0-9-]{{1,39}}/[a-z0-9._-]{{1,100}}$'),
  -- the workflow's file name below `.github/workflows/`, the branch and the commit of the run
  workflow         text        CHECK (workflow ~ '^[A-Za-z0-9._-]{{1,100}}$'),
  branch           text        CHECK (octet_length(branch) BETWEEN 1 AND 255),
  head_sha         text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  run_id           bigint      NOT NULL CHECK (run_id > 0),
  -- the attempt the re-run follows: the newest one the mirror held at the request, else at the claim
  run_attempt      integer     CHECK (run_attempt > 0),
  failed_only      boolean     NOT NULL,
  actor_id         uuid        NOT NULL,
  -- the user's agent that asked; NULL for the user in person
  agent_id         uuid,
  idempotency_key  text        NOT NULL CHECK (idempotency_key ~ '^[A-Za-z0-9_-]{{8,64}}$'),
  state            text        NOT NULL CHECK (state IN ('queued', 'claimed', 'sent', 'refused', 'unsettled')),
  reason           text        CHECK (reason ~ '^[a-z0-9_]{{1,40}}$'),
  created_at       timestamptz NOT NULL,
  claimed_at       timestamptz,
  ended_at         timestamptz,
  UNIQUE (org_id, actor_id, idempotency_key),
  CHECK ((state IN ('queued', 'claimed')) = (ended_at IS NULL)),
  CHECK (state = 'queued' OR state = 'refused' OR claimed_at IS NOT NULL),
  CHECK ((state IN ('refused', 'unsettled')) = (reason IS NOT NULL))
);
-- the requests the job sends, and the claims a stopped hub left behind
CREATE INDEX workflow_run_outside_queued ON hub.workflow_run_outside (created_at, id) WHERE state = 'queued';
CREATE INDEX workflow_run_outside_claimed ON hub.workflow_run_outside (claimed_at, id) WHERE state = 'claimed';

CREATE TRIGGER workflow_run_outside_history AFTER UPDATE OR DELETE ON hub.workflow_run_outside
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

REVOKE ALL ON hub.workflow_run_outside FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.workflow_run_outside TO {writer};
