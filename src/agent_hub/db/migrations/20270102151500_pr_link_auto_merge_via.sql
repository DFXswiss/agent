-- 20270102151500_pr_link_auto_merge_via: who set the auto-merge of a link, a person or a session (ADR-695)
-- requires: 20261211124936_auto_merge
-- requires: 20270101060002_auto_merge_setting_lock_order
--
-- A session may set a link `off`, and the row then names the person the session acts for (`set_by`), so nobody could
-- tell the two apart. `set_via` says it; null is a setting of before this column. A hub of the release before neither
-- reads nor writes it: after a rollback a row it changes keeps the old value until it is set again.

ALTER TABLE hub.pr_link_auto_merge ADD COLUMN set_via text CHECK (set_via IN ('person', 'session'));
