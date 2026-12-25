-- 20261225111114_repair_task: at most one open task per ignored entry of a repository's two lists (ADR-2778)
-- requires: 20261210092540_row_history
--
-- `hub.repair_task`: the task a session captured with `task.capture` to repair an ignored entry of a repository's list
-- of test results or response times (`agent_hub.tasks.requests`). The entry is an opaque tag the device computed under
-- the workgroup key of `epoch` (04-crypto.md section 4.10), as in `hub.dedupe_slot`; the hub reads neither repository
-- nor list nor name. One entry has one row per epoch of the workgroup key, so a rotation of the key opens no second
-- task. The primary key holds one task per tag: a next task takes the row over only once the task it names is closed.
-- `asking_task_id`: the task whose session captured it, for the bound of open repair tasks per task.
--
-- The hub deletes no row (rule E-66); a row taken over keeps its old task in `hub.row_history`. Additive: the previous
-- hub code neither reads nor writes the table.

CREATE TABLE hub.repair_task (
  wg_id           uuid        NOT NULL,
  epoch           integer     NOT NULL CHECK (epoch >= 1),
  tag             text        NOT NULL,
  task_id         uuid        NOT NULL,
  asking_task_id  uuid        NOT NULL,
  taken_at        timestamptz NOT NULL,
  PRIMARY KEY (wg_id, epoch, tag)
);
-- the open repair tasks one task captured (`agent_hub.tasks.requests.MAX_OPEN_REPAIRS`)
CREATE INDEX repair_task_asking ON hub.repair_task (asking_task_id, task_id);

CREATE TRIGGER repair_task_history AFTER UPDATE OR DELETE ON hub.repair_task
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '', '', '');

REVOKE ALL ON hub.repair_task FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.repair_task TO {writer};
