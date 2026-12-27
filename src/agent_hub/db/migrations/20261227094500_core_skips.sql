-- 20261227094500_core_skips: the tests a core repository skips by a marker in its code (ADR-3234)
-- requires: 20261214110324_core_pulls
--
-- `core_skip_read` is the hub's read of one core repository: `started_at` is when the newest one began (it also keeps
-- the wait between two reads across a restart), `head_sha` the commit of `branch` whose markers `core_skip` holds,
-- `markers` their number, counted by the read so that no request counts them, and `read_at` when they were taken over.
-- `failed_at` and `failure` say that the newest read failed, and how; the markers of the one before stay. A read runs
-- while `started_at` lies after both `read_at` and `failed_at`.
--
-- `core_skip` is one marker: the file, the line and its kind (`skip`, `todo`, `fixme`, `failing`), never the name of the
-- test or any other text of the file (rule E-67). A marker the code no longer has gets `gone_at`.
--
-- Both are written by the job `pulls.skips` alone. The hub deletes no row (rule E-66) and keeps every overwritten one.
-- Additive: the previous hub code neither reads nor writes the new tables.

CREATE TABLE hub.core_skip_read (
  org_id     uuid        NOT NULL,
  repo_id    uuid        PRIMARY KEY REFERENCES hub.core_repo (id),
  branch     text        NOT NULL CHECK (octet_length(branch) BETWEEN 1 AND 255),
  started_at timestamptz NOT NULL,
  head_sha   text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  markers    integer     CHECK (markers >= 0),
  read_at    timestamptz,
  failed_at  timestamptz,
  failure    text        CHECK (failure ~ '^[a-z][a-z0-9_]{{0,63}}$'),
  CHECK ((head_sha IS NULL) = (read_at IS NULL)),
  CHECK ((head_sha IS NULL) = (markers IS NULL)),
  CHECK ((failed_at IS NULL) = (failure IS NULL))
);

CREATE TABLE hub.core_skip (
  org_id  uuid    NOT NULL,
  repo_id uuid    NOT NULL REFERENCES hub.core_skip_read (repo_id),
  path    text    NOT NULL CHECK (octet_length(path) BETWEEN 1 AND 1024),
  line    integer NOT NULL CHECK (line >= 1),
  kind    text    NOT NULL CHECK (kind IN ('skip', 'todo', 'fixme', 'failing')),
  gone_at timestamptz,
  PRIMARY KEY (repo_id, path, line)
);

-- the markers of a repository as they are now, however many the commits of the past have left behind
CREATE INDEX core_skip_listed ON hub.core_skip (repo_id) WHERE gone_at IS NULL;

CREATE TRIGGER core_skip_read_history AFTER UPDATE OR DELETE ON hub.core_skip_read
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id', '', '', '', 'started_at');
CREATE TRIGGER core_skip_history AFTER UPDATE OR DELETE ON hub.core_skip
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,path,line', '', '', '');

REVOKE ALL ON hub.core_skip_read, hub.core_skip FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_skip_read, hub.core_skip TO {writer};
