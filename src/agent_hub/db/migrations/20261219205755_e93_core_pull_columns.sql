-- 20261219200001_e93_core_pull_columns: columns for E-93 merge confirmation and file caching
-- requires: 20261219205754_e93_agent_db_authority
--
-- 1. `hub.core_pull.merge_commit_sha`: the merge commit SHA when the PR is merged.
--    The central sync reads this from GitHub and stores it; the merge executor reads it
--    from the DB to confirm the merge (E-93 point 8: independent DB evidence only).
-- 2. `hub.core_pull.merge_queue_entry`: non-null when the PR waits in its base's merge queue.
--    The central sync reads this from GitHub; the executor reads it from the DB instead
--    of calling GitHub.
-- 3. `hub.core_repo_file_cache`: cached file contents the central sync reads from GitHub
--    (e.g., .github/pr-guard.json). Rule modules read from this cache instead of GitHub.
--
-- The hub does not delete (E-66). Grants hold no DELETE.

-- 1. Merge commit SHA for independent DB confirmation (E-93 point 8)
ALTER TABLE hub.core_pull ADD COLUMN merge_commit_sha text
  CHECK (merge_commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');

-- 2. Merge queue entry for DB-based queue checking (E-93 point 8)
ALTER TABLE hub.core_pull ADD COLUMN merge_queue_entry text
  CHECK (octet_length(merge_queue_entry) <= 256);

-- 3. File cache: contents of files the central sync reads and rule modules need
CREATE TABLE hub.core_repo_file_cache (
  repo_id    uuid        NOT NULL REFERENCES hub.core_repo (id),
  path       text        NOT NULL CHECK (octet_length(path) BETWEEN 1 AND 1024),
  ref        text        NOT NULL CHECK (octet_length(ref) BETWEEN 1 AND 64),
  content    text        NOT NULL CHECK (octet_length(content) <= 1048576),
  read_at    timestamptz NOT NULL,
  PRIMARY KEY (repo_id, path, ref)
);

CREATE TRIGGER core_repo_file_cache_history AFTER UPDATE OR DELETE ON hub.core_repo_file_cache
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('', '', 'repo_id,path,ref', '', '', '', 'read_at');

REVOKE ALL ON hub.core_repo_file_cache FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_repo_file_cache TO {writer};

-- Update the core_pull history trigger to exclude new bump columns
DROP TRIGGER core_pull_history ON hub.core_pull;
CREATE TRIGGER core_pull_history AFTER UPDATE OR DELETE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'read_at,written_by,delivery_seq,claimed,changed_at,merge_commit_sha,merge_queue_entry');