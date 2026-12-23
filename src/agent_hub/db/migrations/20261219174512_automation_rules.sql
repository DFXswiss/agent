-- 20261219174512_automation_rules: automation rules, their runs, offers to start an agent and the job's cursor (ADR-906 section 8, WM-14)
-- requires: 20261216091853_work_dates
-- requires: 20261216091619_sprints
--
-- Every column holds an ID, a code of a closed list, a number or a time (02-data-model.md section 2.4.12); the name
-- and the description of a rule are the sealed event `rule.profile` of the organization (`ref` the rule's ID), never a
-- column here (ADR-046).
--
-- `hub.automation_rule`: a rule of an organization, for one topic or for the whole organization (`topic_id` NULL). Its
-- trigger, condition and actions are codes and IDs of the closed catalogs of `agent_hub.automation.catalog`; the
-- condition and the actions name no task (ADR-906 section 12, invariant 4: the catalog refuses every field and function
-- that would). `saved_by` is the person who last saved it, whose rights the rule acts with; `version` counts its saves.
-- `since_seq` is the audit row of its last save (`rule.put`): the rule runs on events after it only, so a rule saved or
-- enabled never acts on a change made before.
-- A rule is disabled or archived, never deleted (E-66): the history trigger `automation_rule_history` keeps every
-- overwritten row.
--
-- `hub.automation_run`: one row per run of a rule on a task, also a run that changed nothing or that the loop
-- protection stopped (`outcome`). `seq` is the audit row of the trigger's event, `event_key` the event's identity for
-- the rule and the task: the unique index `automation_run_once` is the record of "once" - a run and its changes and
-- audit rows commit in one transaction, so a run after a crash finds the row and does not act twice. `chain_id` is the
-- first run of a chain of rules (a run's own ID when no rule caused its event), `depth` its place in the chain.
-- Append-only by grant: the writer may only insert.
--
-- `hub.automation_offer`: an offer to start an agent on a task, recorded by a rule's action; the person answers it once
-- (`taken` or `dismissed`), the row stays (E-66, the history trigger keeps the open row). An open offer whose person can
-- no longer write the task `lapsed` when a rule makes the next offer on it (`answered_at` the time, nobody answered).
--
-- `hub.automation_cursor`: the one row of the job's place in the audit chain (`seq`): the job reads the audit rows after
-- it, in the order of `seq`, which is the order of their commits (every audit row takes the next `seq` under the
-- audit lock, held to its commit, `agent_hub.audit.chain`), so it misses no event. It starts at the newest audit row
-- of the database this migration runs on: no event before the rules existed is replayed. `paused` marks that the
-- feature `work_management` was off at the job's last pass; the first pass after it is on again starts at the newest
-- audit row, so no event of the time off is run. `held_seq` and `held_tries` count the passes a transient error of the
-- database ended at the event of `held_seq` (the cursor stays before it); after the last one the run is recorded
-- `failed` and the cursor moves on.
--
-- The task, its organization and workgroup are plain IDs without a foreign key, as in `hub.task_mention` and
-- `hub.task_due_day`: a foreign key to `hub.task` would take the task's row `FOR KEY SHARE` before the job's own row
-- lock of the task, the order `agent_hub.workitems.store.LOCK_ORDER` keeps writers out of.
--
-- Cost: four new tables and their indexes, the cursor's one row; no existing table is read or locked beyond the one read of the newest
-- audit row (an index-only probe of `hub.audit`'s primary key).

CREATE TABLE hub.automation_rule (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  topic_id      uuid        NULL,
  trigger       text        NOT NULL CONSTRAINT automation_rule_trigger CHECK (trigger IN
                  ('task_created', 'status_changed', 'field_changed', 'children_done', 'pull_opened', 'pull_merged',
                   'due_reached')),
  trigger_field text        NULL CONSTRAINT automation_rule_trigger_field CHECK (trigger_field ~ '^[a-z][a-z0-9_]{0,62}$'),
  condition     jsonb       NOT NULL CONSTRAINT automation_rule_condition CHECK (jsonb_typeof(condition) = 'object'),
  actions       jsonb       NOT NULL CONSTRAINT automation_rule_actions CHECK (jsonb_typeof(actions) = 'array'
                  AND jsonb_array_length(actions) BETWEEN 1 AND 10),
  state         text        NOT NULL CONSTRAINT automation_rule_state CHECK (state IN ('enabled', 'disabled', 'archived')),
  version       integer     NOT NULL CONSTRAINT automation_rule_version CHECK (version BETWEEN 1 AND 1000000),
  saved_by      uuid        NOT NULL,
  saved_at      timestamptz NOT NULL,
  created_by    uuid        NOT NULL,
  created_at    timestamptz NOT NULL,
  archived_by   uuid        NULL,
  archived_at   timestamptz NULL,
  since_seq     bigint      NOT NULL CONSTRAINT automation_rule_since CHECK (since_seq >= 0),
  CONSTRAINT automation_rule_field CHECK ((trigger = 'field_changed') = (trigger_field IS NOT NULL)),
  CONSTRAINT automation_rule_archived CHECK (
    (archived_at IS NULL) = (archived_by IS NULL) AND (state = 'archived') = (archived_at IS NOT NULL)
  )
);
CREATE INDEX automation_rule_org ON hub.automation_rule (org_id, id DESC);
CREATE INDEX automation_rule_live ON hub.automation_rule (org_id, trigger, id) WHERE state = 'enabled';

CREATE TABLE hub.automation_run (
  id            uuid        PRIMARY KEY,
  rule_id       uuid        NOT NULL,
  rule_version  integer     NOT NULL,
  org_id        uuid        NOT NULL,
  wg_id         uuid        NOT NULL,
  task_id       uuid        NOT NULL,
  trigger       text        NOT NULL,
  seq           bigint      NOT NULL CONSTRAINT automation_run_seq CHECK (seq >= 1),
  event_key     text        NOT NULL CONSTRAINT automation_run_event_key CHECK (event_key ~ '^[a-z_]{1,32}:[ -~]{1,160}$'),
  chain_id      uuid        NOT NULL,
  depth         smallint    NOT NULL CONSTRAINT automation_run_depth CHECK (depth BETWEEN 0 AND 100),
  outcome       text        NOT NULL CONSTRAINT automation_run_outcome CHECK (outcome IN
                  ('done', 'unchanged', 'not_matched', 'skipped', 'no_access', 'failed', 'depth', 'loop',
                   'throttled')),
  acted_as      uuid        NOT NULL,
  at            timestamptz NOT NULL
);
CREATE UNIQUE INDEX automation_run_once ON hub.automation_run (rule_id, task_id, event_key);
CREATE INDEX automation_run_task ON hub.automation_run (task_id, id DESC);
CREATE INDEX automation_run_rule ON hub.automation_run (rule_id, wg_id, id DESC);
-- the throttle reads the runs that set out to act alone (`agent_hub.automation.engine.ACTED`), at most its bound
CREATE INDEX automation_run_recent ON hub.automation_run (rule_id, wg_id, at)
  WHERE outcome IN ('done', 'unchanged', 'skipped', 'failed');
CREATE INDEX automation_run_chain ON hub.automation_run (chain_id, rule_id, task_id);

CREATE TABLE hub.automation_offer (
  id           uuid        PRIMARY KEY,
  rule_id      uuid        NOT NULL,
  run_id       uuid        NOT NULL,
  org_id       uuid        NOT NULL,
  wg_id        uuid        NOT NULL,
  task_id      uuid        NOT NULL,
  offered_to   uuid        NULL,
  created_at   timestamptz NOT NULL,
  state        text        NOT NULL CONSTRAINT automation_offer_state CHECK (state IN ('open', 'taken', 'dismissed', 'lapsed')),
  answered_by  uuid        NULL,
  answered_at  timestamptz NULL,
  CONSTRAINT automation_offer_answer CHECK (
    (state = 'open') = (answered_at IS NULL) AND (state IN ('taken', 'dismissed')) = (answered_by IS NOT NULL)
  )
);
CREATE INDEX automation_offer_task ON hub.automation_offer (task_id, id DESC);
CREATE UNIQUE INDEX automation_offer_open ON hub.automation_offer (task_id) WHERE state = 'open';

CREATE TABLE hub.automation_cursor (
  id   smallint    PRIMARY KEY CONSTRAINT automation_cursor_one CHECK (id = 1),
  seq     bigint      NOT NULL CONSTRAINT automation_cursor_seq CHECK (seq >= 0),
  at      timestamptz NOT NULL,
  paused  boolean     NOT NULL DEFAULT FALSE,
  held_seq   bigint   NULL,
  held_tries smallint NOT NULL DEFAULT 0 CONSTRAINT automation_cursor_tries CHECK (held_tries BETWEEN 0 AND 100)
);
INSERT INTO hub.automation_cursor (id, seq, at)
  SELECT 1, COALESCE((SELECT max(seq) FROM hub.audit), 0), now();

CREATE TRIGGER automation_rule_history AFTER UPDATE OR DELETE ON hub.automation_rule
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER automation_offer_history AFTER UPDATE OR DELETE ON hub.automation_offer
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

REVOKE ALL ON hub.automation_rule FROM PUBLIC;
REVOKE ALL ON hub.automation_run FROM PUBLIC;
REVOKE ALL ON hub.automation_offer FROM PUBLIC;
REVOKE ALL ON hub.automation_cursor FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.automation_rule TO {writer};
GRANT SELECT, INSERT ON hub.automation_run TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.automation_offer TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.automation_cursor TO {writer};
