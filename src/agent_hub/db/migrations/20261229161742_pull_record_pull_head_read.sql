-- 20261229161742_pull_record_pull_head_read: a read of GitHub moves the kept head of a pull request outside the core repositories, so a review record of its true head is never refused as stale, and the row names the workgroup that created the pull request (ADR-4405)
-- requires: 20261224121328_pull_record_pull_merge
--
-- - `head_read_at`: the start of the newest read of the hub's own reader that named the head the row keeps; null until
--   one did.
-- - `head_seen_at`: when the hub accepted the session's read that moved the row to its head; null without one. It is
--   apart from `head_at`, which makes the row due for a read of the hub (`pull_record_pull_changed`): the read a verdict
--   names moves no row's turn.
-- - `noted_at`: the time of the newest operation of the platform that registered the row (created, adopted, pushed,
--   rebased). `head_at` alone cannot tell it any more, because a read that moves the head sets `head_at` as well; null
--   on a row from before this column, for which `head_at` counts.
-- - `noted_by`: that operation. Its row of `hub.pr_involvement` carries the opaque tag of the pull request, by which a
--   session's read of the same pull request is known; null on a row from before this column.
-- - `created_wg_id`: the workgroup whose session created the pull request through the platform. The CI controller
--   attributes the checks to it, while `wg_id` follows every later push; null when no session created it or the row is
--   from before this column.
--
-- Nullable columns without a default rewrite no row, and the previous hub code writes and reads as before. The rows are
-- found by the existing indexes. The history trigger is made anew so a read that only confirms the head keeps no
-- version, as for `read_at`; nothing is deleted.

ALTER TABLE hub.pull_record_pull
  ADD COLUMN head_read_at timestamptz NULL,
  ADD COLUMN head_seen_at timestamptz NULL,
  ADD COLUMN noted_at timestamptz NULL,
  ADD COLUMN noted_by uuid NULL,
  ADD COLUMN created_wg_id uuid NULL;

DROP TRIGGER pull_record_pull_history ON hub.pull_record_pull;
CREATE TRIGGER pull_record_pull_history AFTER UPDATE OR DELETE ON hub.pull_record_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'updated_at,read_at,read_due_at,merge_head,merge_base,merge_facts,merge_failure,merge_built_at,merge_asked,head_read_at');
