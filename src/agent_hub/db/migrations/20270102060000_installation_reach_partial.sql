-- 20270102060000_installation_reach_partial: when the kept answer on an installation's repositories may lack some (HOT-33, follow-up of #5535)
-- requires: 20261222193000_pr_link_pull
-- requires: 20270102015100_installation_reach_writable
--
-- An answer of GitHub may lack the repositories of a further installation that could not be verified yet. Kept without
-- saying so, it read like the word that no account writes such a repository, and the branch went to a fork.
-- `partial_at` repeats `read_at` of such an answer. A hub of before moves `read_at` alone; the rights are unknown then
-- anyway (`writes_at`). `partial_owners` names the accounts of whose repositories or rights the answer may hold an older
-- word, the empty name one it does not know; NULL where it does not say of which.
--
-- `sure_at` is the time before which GitHub told of nothing the answer does not know: when the oldest check of an
-- installation it rests on asked GitHub. A delivery since then may say more than the answer.
--
-- `ended_at` is when GitHub last said that the App's own installation is removed or suspended: an answer whose ask began
-- before it never brings the rights back. A hub of before does not write it.
--
-- Additive: no row changes here. The four are ones the history does not keep (`hub.keep_row`).

ALTER TABLE hub.installation_reach
  ADD COLUMN partial_at timestamptz,
  ADD COLUMN partial_owners text[],
  ADD COLUMN sure_at timestamptz,
  ADD COLUMN ended_at timestamptz;

DROP TRIGGER installation_reach_history ON hub.installation_reach;
CREATE TRIGGER installation_reach_history AFTER UPDATE OR DELETE ON hub.installation_reach
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '', 'read_at,failed_at,writes_at,partial_at,partial_owners,sure_at,ended_at');
