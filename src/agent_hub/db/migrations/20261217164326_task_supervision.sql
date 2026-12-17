-- 20261217164326_task_supervision: The hub's supervision of unfinished pull request work of a task (ADR-1490).
--
-- A main session that ends its turn normally while a pull request its task changed after the newest input of a person
-- lacks a clean Review 1 or Review 2 of its current head is woken once by the hub (`agent_hub.supervision`); a session
-- that stops again without progress, a wake that never reached it and a third case under the same input are shown to
-- people. Each row is one event of a task, in order: `woken` (the hub ordered the wake of the session `session_id` for
-- the unfinished heads `heads` under the input of a person at `person_at`, `key` their SHA-256), `delivered` (the
-- device handed the wake `wake_id` to the session), `escalated` (the task is shown to people, `reason`) and `cleared`
-- (nothing is to supervise any more). `heads` names, per pull request, the ID of its row of the hub's state of the core
-- repositories (`core_pull.id`, ADR-1137), its head commit and the review results at that head, never a text, a
-- repository or a number. The table is append-only (E-66: the hub never deletes or overwrites it); the state of a
-- task is its newest rows. Nothing exists before the first decision: the migration changes nothing for anybody.

CREATE TABLE hub.task_supervision (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  task_id     uuid        NOT NULL,
  session_id  uuid        NOT NULL,
  event       text        NOT NULL CHECK (event IN ('woken', 'delivered', 'escalated', 'cleared')),
  key         text        NOT NULL CHECK (key ~ '^[0-9a-f]{{64}}$'),
  person_at   timestamptz NULL,
  heads       jsonb       NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(heads) = 'array'),
  wake_id     uuid        NULL,
  reason      text        NULL CHECK (reason IN ('no_progress', 'undelivered', 'limit')),
  at          timestamptz NOT NULL,
  CHECK ((event = 'delivered') = (wake_id IS NOT NULL)),
  CHECK ((event = 'escalated') = (reason IS NOT NULL))
);

-- the rows of a task in order (the decision, the attention record and the notices read its newest rows)
CREATE INDEX task_supervision_task ON hub.task_supervision (task_id, at, id);
-- the delivery of a wake, once
CREATE UNIQUE INDEX task_supervision_wake ON hub.task_supervision (wake_id) WHERE event = 'delivered';
-- the wakes the devices fetch (`GET /v1/device/notices`, ADR-1191: only the recent ones are read)
CREATE INDEX task_supervision_woken ON hub.task_supervision (at, id) WHERE event = 'woken';

REVOKE ALL ON hub.task_supervision FROM PUBLIC;
GRANT SELECT, INSERT ON hub.task_supervision TO {writer};

CREATE TRIGGER task_supervision_no_change BEFORE UPDATE OR DELETE ON hub.task_supervision
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER task_supervision_no_truncate BEFORE TRUNCATE ON hub.task_supervision
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.task_supervision ENABLE ALWAYS TRIGGER task_supervision_no_change;
ALTER TABLE hub.task_supervision ENABLE ALWAYS TRIGGER task_supervision_no_truncate;
