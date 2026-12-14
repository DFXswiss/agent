-- 20261212151830_milestones: milestones: dated goals of an organization decided by pull requests and checklist items (ADR-1049)
-- requires: 20261212134333_host_bridge_history_polls
-- requires: 20261211141501_monitor
-- requires: 20261211180947_work_watchers
-- requires: 20261210092540_row_history
--
-- ADR-1049 section 1 (02-data-model.md section 2.17). A milestone is a dated goal of an organization (optionally of one
-- workgroup) with a responsible person; its scope is pull requests (link rows of `hub.pr_link`), tasks and checklist
-- items. Every column holds an ID, a time, a code of a closed list or a number: title, goal and item texts are the
-- sealed events `milestone.profile` and `milestone.item` (section 2), never a column here.
--
-- - `milestone`: the target (`target_day`, optional `target_time`, `target_zone`) and the due time the hub computes
--   from it (`agent_hub.milestones.state.due_at`), the responsible person, `reached_at` (set once, latched),
--   `cancelled_at`/`cancelled_by`. The workgroup never changes.
-- - `milestone_pr`, `milestone_task`, `milestone_item`: the scope. Unlinking and removing end a row (`ended_at`,
--   `ended_by`); a tick taken back clears `done_at`/`done_by`. No foreign key to `hub.pr_link`: a person may remove a
--   link row (`pr unlink`), the milestone then shows it as `missing`. `milestone_item.org_id` is the organization of its
--   milestone, the selection of its kept versions (`hub.row_history`).
-- - `milestone_transition`: append-only, every state the hub recorded with its reason codes, its cause and the
--   notification it wrote (section 4).
-- - `milestone_operation`: append-only, the answer of an accepted `milestone.link_pr` or `milestone.link_task` (section
--   8): the link and its state, or the error the work was refused with. A repeated registration answers it from here
--   and never links again (a person may have unlinked or cancelled meanwhile).
--
-- Rule E-66: no grant holds DELETE; the keep triggers of `agent_hub.storage.history.HISTORY` copy every overwritten
-- target, responsible person, tick and end into `hub.row_history`. `notification.kind` gains `milestone.at_risk`,
-- `milestone.overdue` and `milestone.reached` (section 4). Every change is additive: the previous hub code starts on this
-- schema and never reads the new tables.

CREATE TABLE hub.milestone (
  id             uuid        PRIMARY KEY,
  org_id         uuid        NOT NULL,
  wg_id          uuid        NULL,
  responsible_id uuid        NOT NULL,
  target_day     date        NOT NULL CHECK (target_day BETWEEN '1900-01-01' AND '2999-12-31'),
  target_time    time(0)     NULL,
  target_zone    text        NOT NULL CHECK (char_length(target_zone) BETWEEN 1 AND 64),
  due_at         timestamptz NOT NULL,
  reached_at     timestamptz NULL,
  cancelled_at   timestamptz NULL,
  cancelled_by   uuid        NULL,
  created_at     timestamptz NOT NULL,
  created_by     uuid        NOT NULL,
  updated_at     timestamptz NOT NULL,
  updated_by     uuid        NOT NULL,
  CHECK ((cancelled_at IS NULL) = (cancelled_by IS NULL)),
  CHECK (reached_at IS NULL OR cancelled_at IS NULL)
);
CREATE INDEX milestone_open ON hub.milestone (org_id, due_at, id) WHERE reached_at IS NULL AND cancelled_at IS NULL;
CREATE INDEX milestone_ended ON hub.milestone (org_id, updated_at DESC, id DESC)
  WHERE reached_at IS NOT NULL OR cancelled_at IS NOT NULL;

CREATE TABLE hub.milestone_pr (
  id            uuid        PRIMARY KEY,
  milestone_id  uuid        NOT NULL REFERENCES hub.milestone (id),
  wg_id         uuid        NOT NULL,
  epoch         integer     NOT NULL CHECK (epoch >= 1),
  tag           text        NOT NULL CHECK (tag ~ '^[A-Za-z0-9_-]{{43}}$'),
  task_id       uuid        NOT NULL,
  added_at      timestamptz NOT NULL,
  added_by      uuid        NOT NULL,
  session_id    uuid        NULL,
  ended_at      timestamptz NULL,
  ended_by      uuid        NULL,
  CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE UNIQUE INDEX milestone_pr_live ON hub.milestone_pr (milestone_id, wg_id, epoch, tag) WHERE ended_at IS NULL;
CREATE INDEX milestone_pr_link ON hub.milestone_pr (wg_id, epoch, tag) WHERE ended_at IS NULL;

CREATE TABLE hub.milestone_task (
  id            uuid        PRIMARY KEY,
  milestone_id  uuid        NOT NULL REFERENCES hub.milestone (id),
  task_id       uuid        NOT NULL REFERENCES hub.task (id),
  added_at      timestamptz NOT NULL,
  added_by      uuid        NOT NULL,
  session_id    uuid        NULL,
  ended_at      timestamptz NULL,
  ended_by      uuid        NULL,
  CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE UNIQUE INDEX milestone_task_live ON hub.milestone_task (milestone_id, task_id) WHERE ended_at IS NULL;
CREATE INDEX milestone_task_of ON hub.milestone_task (task_id) WHERE ended_at IS NULL;

CREATE TABLE hub.milestone_item (
  id            uuid        PRIMARY KEY,
  milestone_id  uuid        NOT NULL REFERENCES hub.milestone (id),
  org_id        uuid        NOT NULL,
  position      integer     NOT NULL CHECK (position >= 1),
  created_at    timestamptz NOT NULL,
  created_by    uuid        NOT NULL,
  done_at       timestamptz NULL,
  done_by       uuid        NULL,
  ended_at      timestamptz NULL,
  ended_by      uuid        NULL,
  CHECK ((done_at IS NULL) = (done_by IS NULL)),
  CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE INDEX milestone_item_of ON hub.milestone_item (milestone_id, position) WHERE ended_at IS NULL;

CREATE TABLE hub.milestone_transition (
  milestone_id  uuid        NOT NULL REFERENCES hub.milestone (id),
  seq           integer     NOT NULL CHECK (seq >= 1),
  state         text        NOT NULL CHECK (state IN ('open', 'at_risk', 'overdue', 'reached', 'cancelled')),
  reasons       text[]      NOT NULL,
  at            timestamptz NOT NULL,
  cause         text        NOT NULL CHECK (cause IN ('write', 'job')),
  notified      uuid        NULL,
  PRIMARY KEY (milestone_id, seq)
);

CREATE TABLE hub.milestone_operation (
  operation_id  uuid        PRIMARY KEY,
  milestone_id  uuid        NOT NULL,
  link_id       uuid        NULL,
  created       boolean     NULL,
  state         text        NULL CHECK (state IN ('open', 'at_risk', 'overdue', 'reached', 'cancelled')),
  error         text        NULL CHECK (error IN ('not_found', 'rights_denied', 'params_invalid', 'limit_exceeded')),
  reason        text        NULL CHECK (reason IN ('pr_not_linked', 'milestone_ended', 'other_workgroup')),
  at            timestamptz NOT NULL,
  CHECK ((link_id IS NULL) = (error IS NOT NULL)),
  CHECK ((link_id IS NULL) = (created IS NULL) AND (link_id IS NULL) = (state IS NULL)),
  CHECK (reason IS NULL OR error = 'params_invalid')
);

REVOKE ALL ON hub.milestone, hub.milestone_pr, hub.milestone_task, hub.milestone_item, hub.milestone_transition,
  hub.milestone_operation FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.milestone, hub.milestone_pr, hub.milestone_task, hub.milestone_item TO {writer};
GRANT SELECT, INSERT ON hub.milestone_transition, hub.milestone_operation TO {writer};

CREATE TRIGGER milestone_history AFTER UPDATE OR DELETE ON hub.milestone
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', 'responsible_id,target_day,target_time,target_zone,due_at,reached_at,cancelled_at,cancelled_by', '');
CREATE TRIGGER milestone_pr_history AFTER UPDATE OR DELETE ON hub.milestone_pr
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', 'ended_at,ended_by', '');
CREATE TRIGGER milestone_task_history AFTER UPDATE OR DELETE ON hub.milestone_task
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'id', '', 'ended_at,ended_by', '');
CREATE TRIGGER milestone_item_history AFTER UPDATE OR DELETE ON hub.milestone_item
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', 'position,done_at,done_by,ended_at,ended_by', '');
CREATE TRIGGER milestone_transition_no_change BEFORE UPDATE OR DELETE ON hub.milestone_transition
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER milestone_transition_no_truncate BEFORE TRUNCATE ON hub.milestone_transition
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.milestone_transition ENABLE ALWAYS TRIGGER milestone_transition_no_change;
ALTER TABLE hub.milestone_transition ENABLE ALWAYS TRIGGER milestone_transition_no_truncate;
CREATE TRIGGER milestone_operation_no_change BEFORE UPDATE OR DELETE ON hub.milestone_operation
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER milestone_operation_no_truncate BEFORE TRUNCATE ON hub.milestone_operation
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.milestone_operation ENABLE ALWAYS TRIGGER milestone_operation_no_change;
ALTER TABLE hub.milestone_operation ENABLE ALWAYS TRIGGER milestone_operation_no_truncate;

-- `notification_kind_check` gains the three kinds of ADR-1049 section 4. As in 20261211180947_work_watchers, the list
-- is read from the check in the database this runs on and the three are added to it, so a kind another migration
-- admitted (whatever its ID) stays; NOT VALID as before: the existing rows are not scanned.
DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT unnest(ARRAY['milestone.at_risk', 'milestone.overdue', 'milestone.reached'])
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
