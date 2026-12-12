-- 20261211180947_work_watchers: watchers and mentions of a task, a person's notification preferences and the notification kinds of work management (ADR-906 section 9, WM-16a)
--
-- Additive: the previous hub code starts on this schema and writes into it (ADR-906 section 12, invariant 6) - it
-- names none of the new tables, and its upsert of `hub.user_settings` names its own columns, so a row it inserts takes
-- the default of the new column and a row it updates keeps the value.
--
-- `hub.task_watcher`: who watches a task, since when and why (`source`: by choice or added by a person `manual`, as
-- the creator, as an assignee, as a mentioned person, by a rule of ADR-906 section 8). Plaintext metadata - IDs, a code
-- and times. The hub does not delete (E-66): ending a watch sets `ended_at` and `ended_by` once and the row stays;
-- watching again adds a row. At most one open row per task and person (`task_watcher_open`). `task_watcher_list`
-- serves the open watchers of a task, newest first; `task_watcher_user` the question whether a person ended their
-- own watching of a task (an automatic source then adds them no more) and the tasks a person watches. The task, the
-- organization and the users are plain IDs without a foreign key, as in `hub.task_pin` (0096_task_pins): no deletion
-- elsewhere deletes a watch or is blocked by one, and a read joins the rows it needs.
--
-- `hub.task_mention`: whom the client that stored an event of a task named as mentioned in it (the hub cannot read
-- the sealed text). Append-only by grant: one row per event and person (`task_mention_once`), so a repeated request
-- stores and notifies nothing twice.
--
-- `hub.user_settings.work_notifications`: the person's preferences per notification kind of work management, a JSON
-- object from the preference key of a kind to a boolean; a key that is absent counts as true. Existing rows take the
-- default, the empty object: everybody is notified until they say otherwise.
--
-- `notification_kind_check`: the kinds of ADR-906 section 9. `task.assigned`, `task.status`, `task.changed` and
-- `task.mentioned` are written by this package; `task.due`, `sprint.state`, `task.agent_offer` and `automation.notice`
-- are admitted for the packages of their data (WM-09, WM-07, WM-14), which add them to the hub's kind registry
-- (`<area>/notification_kinds.py`) and write no migration of this check - two such migrations written in parallel
-- would each replace the check with the list of their own base and drop the other's kind. For the same reason this
-- migration does not write the list of its own base either: it reads the kinds the check admits in the database it
-- runs on and adds its eight to them, so a kind another migration admitted before it (whatever its ID) stays. NOT
-- VALID as before: the existing rows are not scanned.

CREATE TABLE hub.task_watcher (
  id        uuid        PRIMARY KEY,
  task_id   uuid        NOT NULL,
  org_id    uuid        NOT NULL,
  user_id   uuid        NOT NULL,
  since     timestamptz NOT NULL,
  source    text        NOT NULL CHECK (source IN ('manual', 'creator', 'assignee', 'mention', 'rule')),
  ended_at  timestamptz,
  ended_by  uuid,
  CHECK ((ended_at IS NULL) = (ended_by IS NULL)),
  CHECK (ended_at IS NULL OR ended_at >= since)
);

CREATE UNIQUE INDEX task_watcher_open ON hub.task_watcher (task_id, user_id) WHERE ended_at IS NULL;
CREATE INDEX task_watcher_list ON hub.task_watcher (task_id, since DESC, id DESC) WHERE ended_at IS NULL;
CREATE INDEX task_watcher_user ON hub.task_watcher (user_id, task_id);

REVOKE ALL ON hub.task_watcher FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.task_watcher TO {writer};

CREATE TABLE hub.task_mention (
  id        uuid        PRIMARY KEY,
  org_id    uuid        NOT NULL,
  task_id   uuid        NOT NULL,
  event_id  uuid        NOT NULL,
  user_id   uuid        NOT NULL,
  by_id     uuid        NOT NULL,
  at        timestamptz NOT NULL
);

CREATE UNIQUE INDEX task_mention_once ON hub.task_mention (event_id, user_id);
CREATE INDEX task_mention_task ON hub.task_mention (task_id);

REVOKE ALL ON hub.task_mention FROM PUBLIC;
GRANT SELECT, INSERT ON hub.task_mention TO {writer};

ALTER TABLE hub.user_settings ADD COLUMN work_notifications jsonb NOT NULL DEFAULT '{{}}'::jsonb
  CHECK (jsonb_typeof(work_notifications) = 'object');

DO $kinds$
DECLARE
  admitted text;
BEGIN
  SELECT string_agg(quote_literal(kind), ', ' ORDER BY kind) INTO STRICT admitted FROM (
    SELECT named[1] AS kind
      FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_.]+)''::text', 'g') AS named
     WHERE c.conrelid = 'hub.notification'::regclass AND c.conname = 'notification_kind_check'
    UNION
    SELECT unnest(ARRAY['task.assigned', 'task.status', 'task.changed', 'task.mentioned',
                        'task.due', 'sprint.state', 'task.agent_offer', 'automation.notice'])
  ) kinds;
  ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
  EXECUTE 'ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (' || admitted
    || ')) NOT VALID';
END
$kinds$;
