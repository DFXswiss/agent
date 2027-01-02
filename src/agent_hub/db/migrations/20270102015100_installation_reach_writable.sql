-- 20270102015100_installation_reach_writable: the repositories an installation is known to be allowed to write (HOT-33, follow-up of #5300)
-- requires: 20261222193000_pr_link_pull
-- requires: 20270102001700_installation_reach_read_only
--
-- `read_only` named only the repositories whose installation is known to lack the right to write. A repository of which
-- the answer said nothing, and every row a hub of before the column kept, looked like one it may write.
-- `writable` holds the names of `repos` of which the kept answer itself said that the installation may write contents and
-- pull requests, and `writes_at` repeats `read_at` of that answer. A hub of before moves `read_at` alone, so where the two
-- differ nobody knows the rights, and the hub names no App by this row (`agent_hub.pulls.device_writer`).
--
-- Additive: no row changes here; the hub keeps its next answer, at the first pass after its start, with both columns. A
-- kept answer with the same names and rights moves only times, which the history does not keep (`hub.keep_row`).

ALTER TABLE hub.installation_reach
  ADD COLUMN writable text[] NOT NULL DEFAULT '{{}}',
  ADD COLUMN writes_at timestamptz;

DROP TRIGGER installation_reach_history ON hub.installation_reach;
CREATE TRIGGER installation_reach_history AFTER UPDATE OR DELETE ON hub.installation_reach
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '', 'read_at,failed_at,writes_at');
