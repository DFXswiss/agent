-- 20270102084109_core_pull_awaited: The check results the pull readers still wait for outlast a restart (ADR-4716)
-- requires: 20261214110324_core_pulls
-- requires: 20270101060100_release_tables_lock_order
--
-- `hub.core_pull_awaited`: what the pull readers wait for on the head of a core pull request
-- (`agent_hub.pulls.awaiting`). GitHub may answer with an older state of a head than before; the reader then waits for
-- the result it knew and reads again until an answer confirms it. That answer has overwritten the stored check, so until
-- now only the memory of the process said so, and a restart or a takeover of the reconciliation lost it.
--
-- At most one row per pull request, written in the transaction that stores such an answer. `runs` is an array with one
-- entry per awaited run: its workflow, name, GitHub ID, result, end, and whether GitHub listed it without a workflow.
-- `unordered` says that a run of the head was seen with two results whose ends have no order, `at` when the read began
-- that wrote the row. An empty array says that nothing is awaited: the hub does not delete (E-66), and the writer holds
-- no DELETE. All columns only say what to wait for now, so a change of them keeps no version (bump columns).
--
-- The foreign key locks `core_repo` against writes: this migration runs after the step that takes the tables of its
-- release together (20270101060100_release_tables_lock_order), which holds it already. The table is new and empty.

CREATE TABLE hub.core_pull_awaited (
  repo_id    uuid        NOT NULL REFERENCES hub.core_repo (id),
  number     integer     NOT NULL CHECK (number > 0),
  org_id     uuid        NOT NULL,
  head_sha   text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  runs       jsonb       NOT NULL CHECK (jsonb_typeof(runs) = 'array'),
  unordered  boolean     NOT NULL,
  at         timestamptz NOT NULL,
  PRIMARY KEY (repo_id, number)
);

CREATE TRIGGER core_pull_awaited_history AFTER UPDATE OR DELETE ON hub.core_pull_awaited
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '', 'head_sha,runs,unordered,at');

REVOKE ALL ON hub.core_pull_awaited FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_awaited TO {writer};
