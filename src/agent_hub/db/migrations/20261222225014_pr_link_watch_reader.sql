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
