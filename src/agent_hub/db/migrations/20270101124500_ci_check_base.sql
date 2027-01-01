-- 20270101124500_ci_check_base: a check of the hub's own queue gets the merge base of its head (ADR-1316 P11b)
-- requires: 20261230133000_hub_ci_controller
--
-- `hub.ci_head.base_sha` is the merge base of the head with its base branch. The central synchronizer reads it
-- (`agent_hub.pulls.mergebase`). `hub.ci_check.base_url` is GitHub's short-lived download link of that commit. The
-- device unpacks it beside the head, so a command can judge what the change did to a list or a migration.
--
-- `base_url` opens a private repository for some minutes, as `url` does: only the device of the check gets it, the hub
-- empties it once the device claimed the check or the check ended, and no history row holds it. `base_sha` stays with
-- the head until its checks are started again; that the synchronizer filled it is no version of the row.
--
-- Additive: the previous hub code reads and writes both tables without the two columns, and orders without a base.

ALTER TABLE hub.ci_head ADD COLUMN base_sha text;
ALTER TABLE hub.ci_head ADD CONSTRAINT ci_head_base CHECK (
  base_sha IS NULL OR base_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'
) NOT VALID;
ALTER TABLE hub.ci_check ADD COLUMN base_url text;
ALTER TABLE hub.ci_check ADD CONSTRAINT ci_check_base CHECK (
  base_url IS NULL OR length(base_url) BETWEEN 1 AND 4096
) NOT VALID;
DROP TRIGGER ci_head_history ON hub.ci_head;
CREATE TRIGGER ci_head_history AFTER UPDATE OR DELETE ON hub.ci_head
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'post_after,base_sha');
DROP TRIGGER ci_check_history ON hub.ci_check;
CREATE TRIGGER ci_check_history AFTER UPDATE OR DELETE ON hub.ci_check
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', 'url,base_url', '', '', 'url,url_at,base_url');
