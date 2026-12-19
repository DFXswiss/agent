-- 20261219171500_core_pull_open_history: durable snapshots of the open pull requests of an organization's overview setting, the history of the chart on the Pull Requests page
-- requires: 20261214110324_core_pulls
--
-- The Pull Requests page draws how many pull requests were open at each time (the owner's order of 2026-12-19): an
-- absolute stock, never creations, merges or net changes. The hub holds no reliable history of that stock: it reads a
-- repository only from the time it is listed, so a pull request closed before that is unknown, and `hub.core_pull` keeps
-- only the newest `closed_at`, so the closed spans of a reopened pull request are lost. The history is therefore taken
-- from the activation on, by the job `pulls.open_history` (`agent_hub.pulls.history`), never rebuilt from the past.
--
-- `core_pull_open_snapshot`: at most one row per organization and slot of 30 minutes (`slot`, its start; `at`, the
-- hub's time of the read). In one transaction of REPEATABLE READ the job reads the counts of the overview exactly as
-- `GET /v1/orgs/{org}/pulls/open-counts` answers them (`agent_hub.pulls.overview.counts`): `repos` the setting of that
-- time, `total` the sum of the counts the hub held (null while it held none), `uncounted` the repositories without a
-- current count. `complete` holds when the setting named a repository and every one had a current count: only such a
-- row is a point of the chart; a partial row is shown as missing, never as a smaller figure.
--
-- `core_pull_open_person`: for a complete row only, the open pull requests per responsible person and workgroup at that
-- time (the person of the responsible task of ADR-1137 section 6, `agent_hub.pulls.tasks`: the task's `assignee_id`,
-- else its owner; the workgroup of that task), so a later change of a task's person never rewrites a point, and a reader
-- sees only the rows of the workgroups the reader reads. `unattributed` of the snapshot is the rest of `total`, the pull
-- requests without a responsible task; the rows and it add up to `total`.
--
-- The hub does not delete (E-66): both tables are append-only (no UPDATE, DELETE or TRUNCATE; the grants hold only
-- SELECT and INSERT). Organization, person and workgroup IDs are plain IDs without a foreign key.

CREATE TABLE hub.core_pull_open_snapshot (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  slot          timestamptz NOT NULL,
  at            timestamptz NOT NULL CHECK (at >= slot),
  repos         text[]      NOT NULL,
  total         integer     CHECK (total >= 0),
  uncounted     integer     NOT NULL CHECK (uncounted >= 0),
  complete      boolean     NOT NULL,
  unattributed  integer     CHECK (unattributed >= 0),
  CHECK (NOT complete OR (uncounted = 0 AND total IS NOT NULL AND cardinality(repos) > 0)),
  CHECK (complete = (unattributed IS NOT NULL)),
  CHECK (unattributed IS NULL OR unattributed <= total),
  UNIQUE (org_id, slot)
);

CREATE TABLE hub.core_pull_open_person (
  snapshot_id  uuid        NOT NULL REFERENCES hub.core_pull_open_snapshot (id),
  org_id       uuid        NOT NULL,
  slot         timestamptz NOT NULL,
  person_id    uuid        NOT NULL,
  wg_id        uuid        NOT NULL,
  open         integer     NOT NULL CHECK (open > 0),
  PRIMARY KEY (snapshot_id, person_id, wg_id)
);

-- the read of one person's points over a window: one range of this index
CREATE INDEX core_pull_open_person_read ON hub.core_pull_open_person (org_id, person_id, slot) INCLUDE (wg_id, open);

REVOKE ALL ON hub.core_pull_open_snapshot, hub.core_pull_open_person FROM PUBLIC;
GRANT SELECT, INSERT ON hub.core_pull_open_snapshot, hub.core_pull_open_person TO {writer};

CREATE TRIGGER core_pull_open_snapshot_no_change BEFORE UPDATE OR DELETE ON hub.core_pull_open_snapshot
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER core_pull_open_snapshot_no_truncate BEFORE TRUNCATE ON hub.core_pull_open_snapshot
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.core_pull_open_snapshot ENABLE ALWAYS TRIGGER core_pull_open_snapshot_no_change;
ALTER TABLE hub.core_pull_open_snapshot ENABLE ALWAYS TRIGGER core_pull_open_snapshot_no_truncate;
CREATE TRIGGER core_pull_open_person_no_change BEFORE UPDATE OR DELETE ON hub.core_pull_open_person
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER core_pull_open_person_no_truncate BEFORE TRUNCATE ON hub.core_pull_open_person
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.core_pull_open_person ENABLE ALWAYS TRIGGER core_pull_open_person_no_change;
ALTER TABLE hub.core_pull_open_person ENABLE ALWAYS TRIGGER core_pull_open_person_no_truncate;
