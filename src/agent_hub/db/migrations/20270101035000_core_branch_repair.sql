-- 20270101035000_core_branch_repair: The repair the hub orders for each cause of a red branch, its attempts and its owner (ADR-4983)
-- requires: 20261231070500_core_branch_red
-- requires: 20261228190500_workflow_run_outside
-- requires: 20261226105500_measuring_runs
--
-- `core_branch_repair` is the one repair of a cause of a red branch (`agent_hub.redrepair`): its state, why, and which
-- attempt it is at. The unique key on `cause_id` holds for ever, so no second repair of a cause can exist. `shares_id`
-- is the repair of another branch it shares, `run_id` the measuring run it is tied to, `next_at` when a pause ends and
-- `head_sha` the head of the branch when the state was written. `held_since` is when a re-run was first refused for a
-- moment; it stays through every later state, so the cause waits for that only once.
--
-- `core_branch_repair_order` is one message to a task: an `order` per attempt, and one `ended` when the cause is over.
-- `failed_at` and `failed` say when and why an attempt counts as failed; an order taken back with the cause has neither
-- and is never listed again, because its repair has ended. `task_created`: the hub created the task for this order, so it
-- closes the task when the order reached nobody.
--
-- `core_branch_repair_owner` names who owns the tasks the hub creates for a repository; an admin names only themself.
-- Without `owner_id` and `wg_id` the setting was taken back.
--
-- `workflow_run_request` gains the requests of the hub itself: `red_cause_id` instead of `actor_id`, only as a re-run of
-- failed jobs, and one per commit and workflow. The previous hub code would judge such a request without a user and
-- refuse it; it never sends one. The hub deletes no row (rule E-66).

CREATE TABLE hub.core_branch_repair (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  repo_id     uuid        NOT NULL REFERENCES hub.core_repo (id),
  cause_id    uuid        NOT NULL UNIQUE REFERENCES hub.core_branch_red_cause (id),
  state       text        NOT NULL CHECK (state IN ('waiting', 'rerun', 'measuring', 'ordered', 'paused', 'shared',
                                                    'person', 'ended')),
  reason      text        NOT NULL CHECK (reason ~ '^[a-z][a-z_]{{0,63}}$'),
  attempt     integer     NOT NULL DEFAULT 0 CHECK (attempt BETWEEN 0 AND 3),
  -- a row of this table; no foreign key, because a restored backup writes the rows of a table in any order
  shares_id   uuid,
  run_id      uuid        REFERENCES hub.measuring_run (id),
  head_sha    text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  since       timestamptz NOT NULL,
  next_at     timestamptz,
  ended_at    timestamptz,
  held_since  timestamptz,
  CONSTRAINT core_branch_repair_ended CHECK ((state = 'ended') = (ended_at IS NOT NULL)),
  CONSTRAINT core_branch_repair_paused CHECK ((state = 'paused') = (next_at IS NOT NULL)),
  CONSTRAINT core_branch_repair_shared CHECK ((state = 'shared') = (shares_id IS NOT NULL)),
  CONSTRAINT core_branch_repair_measuring CHECK ((state = 'measuring') = (run_id IS NOT NULL))
);
CREATE INDEX core_branch_repair_open ON hub.core_branch_repair (org_id, repo_id) WHERE ended_at IS NULL;

CREATE TABLE hub.core_branch_repair_order (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  repair_id     uuid        NOT NULL REFERENCES hub.core_branch_repair (id),
  kind          text        NOT NULL CHECK (kind IN ('order', 'ended')),
  attempt       integer     NOT NULL CHECK (attempt BETWEEN 1 AND 3),
  task_id       uuid        NOT NULL REFERENCES hub.task (id),
  ordered_at    timestamptz NOT NULL,
  delivered_at  timestamptz,
  delivered_by  uuid,
  -- the main session that got it
  session_id    uuid,
  failed_at     timestamptz,
  failed        text        CHECK (failed ~ '^[a-z][a-z_]{{0,63}}$'),
  task_created  boolean     NOT NULL DEFAULT false,
  CONSTRAINT core_branch_repair_order_delivered CHECK (num_nonnulls(delivered_at, delivered_by, session_id) IN (0, 3)),
  CONSTRAINT core_branch_repair_order_failed CHECK ((failed_at IS NULL) = (failed IS NULL)),
  CONSTRAINT core_branch_repair_order_attempt UNIQUE (repair_id, kind, attempt)
);
CREATE UNIQUE INDEX core_branch_repair_order_ended ON hub.core_branch_repair_order (repair_id) WHERE kind = 'ended';
-- what a task's session has still to get
CREATE INDEX core_branch_repair_order_open ON hub.core_branch_repair_order (task_id)
  WHERE delivered_at IS NULL AND failed_at IS NULL;

CREATE TABLE hub.core_branch_repair_owner (
  repo_id   uuid        PRIMARY KEY REFERENCES hub.core_repo (id),
  org_id    uuid        NOT NULL,
  owner_id  uuid,
  wg_id     uuid,
  set_by    uuid        NOT NULL,
  set_at    timestamptz NOT NULL,
  CONSTRAINT core_branch_repair_owner_whole CHECK (num_nonnulls(owner_id, wg_id) IN (0, 2)),
  CONSTRAINT core_branch_repair_owner_self CHECK (owner_id IS NULL OR owner_id = set_by)
);

ALTER TABLE hub.workflow_run_request
  ALTER COLUMN actor_id DROP NOT NULL,
  ADD COLUMN red_cause_id uuid REFERENCES hub.core_branch_red_cause (id),
  ADD CONSTRAINT workflow_run_request_asked CHECK (num_nonnulls(actor_id, red_cause_id) = 1),
  ADD CONSTRAINT workflow_run_request_hub CHECK (
    red_cause_id IS NULL OR (action = 'rerun' AND failed_only AND NOT heavy AND number IS NULL AND agent_id IS NULL));
CREATE UNIQUE INDEX workflow_run_request_red_once ON hub.workflow_run_request (org_id, repo, head_sha, workflow)
  WHERE red_cause_id IS NOT NULL;
CREATE INDEX workflow_run_request_red_cause ON hub.workflow_run_request (red_cause_id) WHERE red_cause_id IS NOT NULL;

CREATE TRIGGER core_branch_repair_history AFTER UPDATE OR DELETE ON hub.core_branch_repair
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER core_branch_repair_order_history AFTER UPDATE OR DELETE ON hub.core_branch_repair_order
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER core_branch_repair_owner_history AFTER UPDATE OR DELETE ON hub.core_branch_repair_owner
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id', '', '', '');

REVOKE ALL ON hub.core_branch_repair, hub.core_branch_repair_order, hub.core_branch_repair_owner FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_branch_repair, hub.core_branch_repair_order, hub.core_branch_repair_owner
  TO {writer};
