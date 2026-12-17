-- 20261217214854_core_repo_reconciled: A completed reconciliation of a core repository is marked, and a wake of the supervision whose case resolved is ended (ADR-1490).
-- requires: 20261217164326_task_supervision
--
-- `hub.core_repo.reconciled_at` is the start time of the newest reconciliation of the repository by the hub's own
-- reader that completed: every page of its open pull requests was answered and every pull request that reconciliation
-- queued because its state differed was read and written (`agent_hub.pulls.reader`, ADR-1137 section 3). `read_at`
-- is no such mark: the reader writes it with the repository's facts right after the first page, before the later pages
-- and the queued reads, and a hold of the rate guard or GitHub ends the pass with those reads still queued. A pass
-- ended by a hold or a failure leaves the column as it was. NULL: no completed reconciliation since this migration
-- (no backfill; the supervision then waits at most its bound, `agent_hub.supervision.rules.READ_BOUND`).
--
-- The column is a bump column of the history trigger, as `read_at` is: every completed reconciliation moves it, about
-- once a minute per repository, without any other change of the row, and a version per minute would keep nothing but
-- a time (`hub.keep_row()`, `agent_hub.storage.history`); any other change of the row keeps its old value with the rest.
--
-- `hub.task_supervision` gets the event `resolved`: a wake whose case resolved (the reviews exist, the task closed, a
-- person stopped or interrupted the session, the working mode coordinator took over) is ended by it, so the wake is no
-- longer listed to the device and the task no longer a candidate of every pass. The table stays append-only.
--
-- The previous hub code runs on this schema unchanged: it does not name the new column and writes no `resolved` row.

ALTER TABLE hub.core_repo ADD COLUMN reconciled_at timestamptz NULL;

-- the history trigger of `20261214110324_core_pulls` with `reconciled_at` among its bump columns
DROP TRIGGER core_repo_history ON hub.core_repo;
CREATE TRIGGER core_repo_history AFTER UPDATE OR DELETE ON hub.core_repo
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at,reconciled_at');

ALTER TABLE hub.task_supervision DROP CONSTRAINT task_supervision_event_check;
ALTER TABLE hub.task_supervision ADD CONSTRAINT task_supervision_event_check
  CHECK (event IN ('woken', 'delivered', 'escalated', 'cleared', 'resolved'));
