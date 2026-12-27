-- 20261226090000_core_lists: the lists of test runs and response times of the core repositories (ADR-2784)
-- requires: 20261214110324_core_pulls
--
-- `core_list` is one file of a core repository on one branch (`develop`, `staging`): the list of its test runs
-- (`test-results`) or of its response times (`response-times`). `seen_sha` is the blob ID GitHub named last, NULL for
-- a branch without the file, `seen_at` when it was named first, NULL while GitHub never answered; `failed_at` is
-- since when GitHub fails on this file, NULL while it answers. `blob_sha` is the file whose rows `core_list_row`
-- holds, taken over at `written_at`; `refused_sha` is a file the hub did not take over, with its reason (`refused`).
-- The rows are the current ones exactly while `blob_sha` = `seen_sha` and `failed_at` is NULL. `asked_at` is when the
-- hub last asked GitHub for the content of lists of the repository, the same on all of its files: the wait between
-- two questions holds across a restart.
--
-- `core_list_row` is one row of such a file: `state` `run` (it has a run or a measurement), `never` or `unreadable`;
-- `at` its time, `duration` in seconds for a test run and in ms for an endpoint; `ignored_until` as the file has it
-- (`ignored_unreadable` for a text that is no time). Whether a row is due or red depends on the time of the question
-- and is stored nowhere. A row the file no longer has gets `gone_at`.
--
-- Both are written by the job `pulls.read` alone. The hub deletes no row (rule E-66) and keeps every overwritten one.
-- Additive: the previous hub code neither reads nor writes the new tables.

CREATE TABLE hub.core_list (
  org_id       uuid        NOT NULL,
  repo_id      uuid        NOT NULL REFERENCES hub.core_repo (id),
  branch       text        NOT NULL CHECK (branch IN ('develop', 'staging')),
  list         text        NOT NULL CHECK (list IN ('test-results', 'response-times')),
  path         text        NOT NULL CHECK (octet_length(path) BETWEEN 1 AND 1024),
  seen_sha     text        CHECK (seen_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  seen_at      timestamptz,
  failed_at    timestamptz,
  blob_sha     text        CHECK (blob_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  written_at   timestamptz,
  refused_sha  text        CHECK (refused_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  refused      text        CHECK (refused IN ('unreadable', 'too_large')),
  asked_at     timestamptz,
  PRIMARY KEY (repo_id, branch, list),
  CHECK (seen_at IS NOT NULL OR (seen_sha IS NULL AND failed_at IS NOT NULL)),
  CHECK ((blob_sha IS NULL) = (written_at IS NULL)),
  CHECK ((refused_sha IS NULL) = (refused IS NULL))
);

CREATE TABLE hub.core_list_row (
  org_id        uuid        NOT NULL,
  repo_id       uuid        NOT NULL,
  branch        text        NOT NULL,
  list          text        NOT NULL,
  entry         text        NOT NULL CHECK (octet_length(entry) BETWEEN 1 AND 1024),
  state         text        NOT NULL CHECK (state IN ('run', 'never', 'unreadable')),
  at            timestamptz,
  duration      double precision CHECK (duration >= 0),
  cores         integer     CHECK (cores >= 0),
  result        text        CHECK (result IN ('pass', 'fail')),
  ignored_until timestamptz,
  ignored_unreadable boolean NOT NULL DEFAULT false,
  gone_at       timestamptz,
  PRIMARY KEY (repo_id, branch, list, entry),
  FOREIGN KEY (repo_id, branch, list) REFERENCES hub.core_list (repo_id, branch, list),
  CHECK (state <> 'run' OR at IS NOT NULL)
);

-- the rows of a list as it is now, however many the files of the past have left behind
CREATE INDEX core_list_row_listed ON hub.core_list_row (repo_id, branch, list) WHERE gone_at IS NULL;

CREATE TRIGGER core_list_history AFTER UPDATE OR DELETE ON hub.core_list
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,branch,list', '', '', '', 'asked_at');
CREATE TRIGGER core_list_row_history AFTER UPDATE OR DELETE ON hub.core_list_row
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,branch,list,entry', '', '', '');

REVOKE ALL ON hub.core_list, hub.core_list_row FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_list, hub.core_list_row TO {writer};
