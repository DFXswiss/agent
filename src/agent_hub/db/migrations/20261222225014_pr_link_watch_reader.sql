-- 20261222225014_pr_link_watch_reader: the watch rows the hub's reader may settle, by an index (ADR-1191)
-- requires: 20261221213001_pr_watch_pull
--
-- `watch.reader_ended` (the job `contexts.pr_watch_outcomes`, ADR-608 amendment of 2026-12-22) stores the state the
-- hub's reader keeps of a closed task's link on its watch row. Its candidates are the watch rows that name a core pull
-- request (`repo_id`) and are not `merged` yet, which it reads in the order of their keys: with this index it reads
-- just those rows in that order and the rest of each candidate by primary key, never every row of `hub.pr_link_watch`
-- or `hub.pr_link` of all workgroups (Review 2 of #2047). A row the reader settled `merged` leaves the index. Additive;
-- built inside the transaction like `pr_link_open` (`hub.pr_link_watch` holds one row per watched link).
CREATE INDEX pr_link_watch_reader ON hub.pr_link_watch (wg_id, epoch, tag COLLATE "C")
    WHERE repo_id IS NOT NULL AND state <> 'merged';

-- The same write clears columns of a link's watch row that the row history did not watch: the device's `reason` and
-- `conflict_at`. So that no overwritten value is lost (E-66), the history of `hub.pr_link_watch` now also watches
-- `reason`, `conflict_at`, `repo_id`, `number`, `text_codes` and `text_at` (`agent_hub.storage.history`): an update
-- that changes one of them, by this write or by a device's report (`POST /v1/device/pr-watch`), keeps the old row in
-- `hub.row_history`.
DROP TRIGGER pr_link_watch_history ON hub.pr_link_watch;
CREATE TRIGGER pr_link_watch_history AFTER UPDATE OR DELETE ON hub.pr_link_watch
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id,epoch,tag', '',
    'state,conflict_key,conflict_since,told_key,told_at,told_session_id,reason,conflict_at,repo_id,number,text_codes,text_at',
    '');
