-- 20261222203500_hub_start: one row per start and per orderly stop of the hub process, the evidence of its restarts
-- requires: 20261215135002_event_contents_cleanup
--
-- `hub_start`: append-only, one row `start` per start of the hub process (the job `health.restarts`,
-- `agent_hub.health.restarts`) and one row `stop` per orderly shutdown of a process that recorded its start. A start
-- names the version and the commit of the hub, whether the row before it is a `stop` (`clean`; NULL for the first row
-- of the database) and the `oom_kill` count of the container's cgroup v2 `memory.events` read at the start (NULL where
-- it cannot be read). A stop names neither. No row is ever changed or deleted (E-66): the writer may only read and
-- insert, and the triggers refuse an update, a delete and a truncate. A few rows a day; the index serves the bounded
-- reads of the starts of the last 24 hours and of the newest row.

CREATE TABLE hub.hub_start (
  id          uuid        PRIMARY KEY,
  kind        text        NOT NULL CHECK (kind IN ('start', 'stop')),
  at          timestamptz NOT NULL,
  version     text        NOT NULL CHECK (length(version) BETWEEN 1 AND 64),
  commit_sha  text        NOT NULL CHECK (commit_sha = 'unknown' OR (length(commit_sha) = 40 AND commit_sha ~ '^[0-9a-f]+$')),
  clean       boolean     CHECK (kind = 'start' OR clean IS NULL),
  oom_kill    bigint      CHECK (oom_kill IS NULL OR (oom_kill >= 0 AND kind = 'start'))
);
CREATE INDEX hub_start_at ON hub.hub_start (at);

REVOKE ALL ON hub.hub_start FROM PUBLIC;
GRANT SELECT, INSERT ON hub.hub_start TO {writer};

CREATE TRIGGER hub_start_no_change BEFORE UPDATE OR DELETE ON hub.hub_start
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER hub_start_no_truncate BEFORE TRUNCATE ON hub.hub_start
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.hub_start ENABLE ALWAYS TRIGGER hub_start_no_change;
ALTER TABLE hub.hub_start ENABLE ALWAYS TRIGGER hub_start_no_truncate;
