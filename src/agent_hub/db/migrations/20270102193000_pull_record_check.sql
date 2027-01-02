-- 20270102193000_pull_record_check: Which green read of a pull request outside the core repositories no longer holds, and GitHub's ID of a created pull request the hub keeps no row of
-- requires: 20261223213000_pull_record_pull
-- requires: 20270102150000_pull_record_pull_drafts
--
-- - `hub.pull_record_check`: one row per organization, repository and head at which GitHub's delivery named a check or a
--   workflow that started or did not succeed (`told_at`, the hub's time of the newest one), written in the transaction
--   of the delivery. `seen_at` is when the newest read of that head began that the hub stored. While `told_at` is the
--   later one, or no read followed, a green state the hub read before decides nothing
--   (`agent_hub.records.outside_checks.STALE`). A table of its own, so the relay of the deliveries waits for no row of
--   `pull_record_pull`. Overwritten, never deleted (E-66); a change of its two times keeps no version.
-- - `hub.pull_record_created`: GitHub's ID of a pull request a device's operation created, where the device named no
--   head, by that operation (`agent_hub.records.outside_created`). The hub makes the missing row of
--   `pull_record_pull` only for the pull request GitHub still names with this ID. Written once, never changed.
--
-- Both tables are new and empty, and neither has a foreign key, so the migration locks no table a running hub uses. The
-- previous hub code runs on this schema unchanged.

CREATE TABLE hub.pull_record_check (
  org_id    uuid        NOT NULL,
  repo      text        NOT NULL CHECK (repo ~ '^[a-z0-9][a-z0-9-]{{0,38}}/[a-z0-9._-]{{1,100}}$'),
  head_sha  text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  told_at   timestamptz NOT NULL,
  seen_at   timestamptz NULL,
  PRIMARY KEY (org_id, repo, head_sha)
);

CREATE TRIGGER pull_record_check_history AFTER UPDATE OR DELETE ON hub.pull_record_check
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id,repo,head_sha', '', '', '', 'told_at,seen_at');

REVOKE ALL ON hub.pull_record_check FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pull_record_check TO {writer};

CREATE TABLE hub.pull_record_created (
  operation_id  uuid         PRIMARY KEY,
  org_id        uuid         NOT NULL,
  pull_id       bigint       NOT NULL CHECK (pull_id > 0),
  kept_at       timestamptz  NOT NULL
);

REVOKE ALL ON hub.pull_record_created FROM PUBLIC;
GRANT SELECT, INSERT ON hub.pull_record_created TO {writer};

CREATE TRIGGER pull_record_created_no_change BEFORE UPDATE OR DELETE ON hub.pull_record_created
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER pull_record_created_no_truncate BEFORE TRUNCATE ON hub.pull_record_created
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.pull_record_created ENABLE ALWAYS TRIGGER pull_record_created_no_change;
ALTER TABLE hub.pull_record_created ENABLE ALWAYS TRIGGER pull_record_created_no_truncate;
