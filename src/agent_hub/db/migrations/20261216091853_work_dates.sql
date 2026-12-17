-- 20261216091853_work_dates: start and due dates of a task and the record of its due days (ADR-906 section 5, WM-09)
-- requires: 20261214072516_work_logs
--
-- `task.start_date` and `task.due_date` are calendar days without a time zone (02-data-model.md section 2.4.10), NULL
-- without one. Each is a day of the years 1900 to 2999 (`agent_hub.tasks.days.DAY_MIN` and `DAY_MAX`, the one bound of
-- the fields route, the contract `work_day`, the query language and the agent tool; a test compares them with these
-- CHECKs), and the start is never after the due date (`task_dates_order`). Existing tasks take NULL, which needs no
-- rewrite of their rows. The previous hub code names neither column: its inserts take NULL and it never writes them
-- (ADR-906 section 12, invariant 6).
--
-- Indexes: `task_due` and `task_start` serve a query over a date within the workgroup of the task list (ADR-906 section
-- 6), `task_due_open` the scan of the due-day job (`agent_hub.dates.due`): the open tasks whose due date is the day.
-- `task_topic_epic` holds the tasks of a topic that can be of level epic (`issue_type` epic, or an own type), by rank:
-- the timeline (`agent_hub.dates.timeline`) reads a topic's epics through it, not through every task of the topic.
--
-- `hub.task_due_day`: the record of the due-day job, one row per task and UTC day on which the task's due day was
-- reached (ADR-906 section 9, invariant 15: the hub's day without a reader is the UTC day). It is the record of "once"
-- (`PRIMARY KEY (task_id, day)`: the job inserts with ON CONFLICT DO NOTHING and notifies only for the rows it
-- inserted, so two runs at once and a run after a crash notify nobody twice) and the event a later package's rules
-- consume (ADR-906 section 8, WM-14: the trigger "a due day reached" reads the rows in the order of `task_due_day_order`,
-- `at` then `task_id`). Append-only by grant (E-66): the writer may only insert. IDs, a day and a time; the task,
-- its organization and workgroup are plain IDs without a foreign key, as in `hub.task_mention`.
--
-- History: `task_history_dates` keeps every overwritten date in `hub.row_history`, whichever writer overwrites it.

ALTER TABLE hub.task ADD COLUMN start_date date NULL
  CONSTRAINT task_start_date CHECK (start_date BETWEEN DATE '1900-01-01' AND DATE '2999-12-31');
ALTER TABLE hub.task ADD COLUMN due_date date NULL
  CONSTRAINT task_due_date CHECK (due_date BETWEEN DATE '1900-01-01' AND DATE '2999-12-31');
ALTER TABLE hub.task ADD CONSTRAINT task_dates_order CHECK (start_date <= due_date);

CREATE INDEX task_due ON hub.task (wg_id, due_date) WHERE due_date IS NOT NULL;
CREATE INDEX task_start ON hub.task (wg_id, start_date) WHERE start_date IS NOT NULL;
CREATE INDEX task_due_open ON hub.task (due_date, id) WHERE due_date IS NOT NULL AND status <> 'completed';
CREATE INDEX task_topic_epic ON hub.task (topic_id, rank) WHERE issue_type IN ('epic', 'custom');

CREATE TABLE hub.task_due_day (
  task_id  uuid        NOT NULL,
  day      date        NOT NULL,
  org_id   uuid        NOT NULL,
  wg_id    uuid        NOT NULL,
  at       timestamptz NOT NULL,
  PRIMARY KEY (task_id, day)
);

CREATE INDEX task_due_day_order ON hub.task_due_day (at, task_id);

REVOKE ALL ON hub.task_due_day FROM PUBLIC;
GRANT SELECT, INSERT ON hub.task_due_day TO {writer};

CREATE TRIGGER task_history_dates AFTER UPDATE ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'start_date,due_date', '');
