-- 20261225111114_entry_repair: who repairs an ignored entry of a repository's two lists, at most one target per entry (ADR-2778)
-- requires: 20261210092540_row_history
--
-- `hub.entry_repair`: the task or the pull request that repairs an ignored entry of a repository's list of test results
-- or response times, assigned by a session with `task.capture` (`agent_hub.tasks.repairs`). The entry is kept in the
-- clear, so a page can show who repairs it: the core repository (`repo_id`), the list and the entry's name as the
-- list's first column holds it. The primary key holds one target per entry, for every workgroup of the organization
-- (a core repository belongs to one). Exactly one of `task_id` and `number`, a pull request of the same repository.
--
-- Whether the target is still open is read from the task (`hub.task.state`) and the pull request
-- (`hub.core_pull.state`), never kept here: a next assignment takes the row over only once its target is closed or
-- merged. `asking_task_id`: the task whose session assigned it, for the bound of open assignments per task;
-- `operation_id`: the operation that did, so its repetition answers the same.
--
-- The hub deletes no row (rule E-66); a row taken over keeps its old target in `hub.row_history`. Additive: the
-- previous hub code neither reads nor writes the table.

CREATE TABLE hub.entry_repair (
  org_id          uuid        NOT NULL,
  repo_id         uuid        NOT NULL REFERENCES hub.core_repo (id),
  list            text        NOT NULL CHECK (list IN ('test-results', 'response-times')),
  entry           text        NOT NULL CHECK (char_length(entry) BETWEEN 1 AND 200),
  task_id         uuid,
  number          integer     CHECK (number > 0),
  asking_task_id  uuid        NOT NULL,
  operation_id    uuid        NOT NULL,
  assigned_at     timestamptz NOT NULL,
  PRIMARY KEY (repo_id, list, entry),
  CHECK (num_nonnulls(task_id, number) = 1)
);
-- the open assignments one task's sessions made (`agent_hub.tasks.repairs.MAX_OPEN`)
CREATE INDEX entry_repair_asking ON hub.entry_repair (asking_task_id);

CREATE TRIGGER entry_repair_history AFTER UPDATE OR DELETE ON hub.entry_repair
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,list,entry', '', '', '');

REVOKE ALL ON hub.entry_repair FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.entry_repair TO {writer};
