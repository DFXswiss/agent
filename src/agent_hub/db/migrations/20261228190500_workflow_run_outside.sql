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
-- One user's `idempotency_key` names one request of an organization over both tables. The previous hub code asks only
-- `workflow_run_request` for a key, so the database holds the rule for its writes too: the trigger `workflow_run_key`
-- of both tables looks the key up in the other one, by the unique index each has, and refuses a taken one as a unique
-- violation that says nothing of the other request. The previous hub code answers it `503 unavailable`, stores nothing
-- and sends nothing. The trigger first takes the lock both hub versions take for a key (`store.KEY_LOCK`), so of two
-- inserts at once the second sees the first. A restore runs alone and writes rows that held the rule already
-- (`agent_hub.restoring`): it takes no lock per row.
--
-- Clear columns only: IDs, times, the names a request carries and codes. Additive: `workflow_run_request` gains that
-- trigger and keeps its columns and rows. The hub deletes no row (rule E-66), and every update keeps the old values in
-- `hub.row_history`.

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

CREATE FUNCTION hub.workflow_run_key() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NEW;
  END IF;
  PERFORM pg_advisory_xact_lock(
    hashtextextended(concat_ws(':', NEW.org_id, NEW.actor_id, NEW.idempotency_key), 1260));
  -- a statement of its own after the lock: it sees what the transaction it waited for committed
  IF TG_TABLE_NAME = 'workflow_run_outside' THEN
    PERFORM 1 FROM hub.workflow_run_request r
      WHERE r.org_id = NEW.org_id AND r.actor_id = NEW.actor_id AND r.idempotency_key = NEW.idempotency_key;
  ELSE
    PERFORM 1 FROM hub.workflow_run_outside o
      WHERE o.org_id = NEW.org_id AND o.actor_id = NEW.actor_id AND o.idempotency_key = NEW.idempotency_key;
  END IF;
  IF FOUND THEN
    RAISE EXCEPTION 'the idempotency key is taken' USING ERRCODE = 'unique_violation';
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.workflow_run_key() FROM PUBLIC;

CREATE TRIGGER workflow_run_key BEFORE INSERT ON hub.workflow_run_outside
  FOR EACH ROW EXECUTE FUNCTION hub.workflow_run_key();
CREATE TRIGGER workflow_run_key BEFORE INSERT ON hub.workflow_run_request
  FOR EACH ROW EXECUTE FUNCTION hub.workflow_run_key();

REVOKE ALL ON hub.workflow_run_outside FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.workflow_run_outside TO {writer};
