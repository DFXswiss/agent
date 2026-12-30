-- 20261229140500_pull_figures: the facts and figures of the page Pull Requests, worked out outside the request and stored as the page shows them
-- requires: 20261222132551_core_pull_open_history_age
--
-- agent.dfx.swiss shows only what lies in the hub's database exactly as shown, worked out before the page asks (KONZEPT
-- E-101, ADR-1516 section 13). The reads of the open pull requests worked out state, blockers, next actor, age, totals
-- and the gaps of the chart at each request; now the jobs `coordinator.next_steps` (`agent_hub.pulls.shown`) and
-- `pulls.open_history` (`agent_hub.pulls.history`) store them here and a request selects and sorts stored rows.
--
-- `core_pull_shown`: one row per open pull request with what a list shows of it and selects it by. `counted`: open, of a
-- repository of the overview setting with a current count; a list holds exactly the counted rows and a figure counts
-- exactly them. `age_hours`: the largest bound (24, 72, 168 or 720 hours) it is open for longer than, else 0. A pull
-- request that ended keeps its last row, no longer counted. `work`, `outside` and `wgs` are what happens next on it for a
-- caller who reads all of `wgs` and for every other one (ADR-3368): in this row and no longer in `core_pull_next`, which
-- a hub of the release before still writes during the deployment, so its step never stands beside the facts of this row.
-- `core_pull_next` stays for that hub, and for one that is rolled back.
--
-- `core_pull_counted`: one row per organization with a setting. `repos`: its repositories in order, each with its name,
-- the ID of its listed row, `current` and `worked_at`: when a pass last worked out every open pull request of it. Only
-- such a pass with a current read gives it a current count, which it keeps while its read is current and `worked_at` is
-- at most ten minutes back, so the last facts of a pull request the hub cannot work out again are not shown as present
-- ones for longer. `size`: how many they are;
-- `uncounted`: how many of them have no current count; `known`: at least one has one, so the totals are known.
-- `counted_at`: when a pass last worked out every open pull request of the repositories with a current read and checked
-- the rows and the figures against each other, null until the first one.
--
-- `core_pull_figure`: the figures over the counted rows. Scope: the whole setting (`wg_id` null), a workgroup, or a
-- workgroup and a person; `age` (`all`, or longer than `24h`, `3d`, `7d`); `kind` (`all`, `feature`, `release`); `name`
-- with its `key` (`open`; `state`, `next`, `repo`: the ID; `no_task`). A figure that fell to nothing stays as 0, and one
-- without a row is 0.
--
-- `core_pull_open_slot`, `core_pull_open_point`: the history as the chart draws it. A slot of 30 minutes is `complete`,
-- `partial` or `missing`, also one the hub took no snapshot of; `state_aged` is the same for the figures by age, `absent`
-- for a complete slot from before them. A complete slot has one point per scope with an open pull request; the person is
-- a user, never an agent. Both are append-only (E-66). `core_pull_open_window`: what the chart says of a window of days
-- and an age, replaced when it changes.
--
-- Back-fill: `core_pull_counted` gets one row per stored setting (at most one per organization), no repository of it
-- counted yet, so the reads name the setting at once. The first pass of each job fills the rest from the stored rows,
-- the history from the snapshots of `20261219191842_core_pull_open_history` a day per transaction, within a minute after
-- the start; until then the reads name no total and an empty history. The previous hub code runs on this schema
-- unchanged, and the snapshots it takes meanwhile are settled by the next pass of this one.
--
-- IDs, times, counts, fixed words and repository names only.

CREATE TABLE hub.core_pull_shown (
  pull_id    uuid        PRIMARY KEY REFERENCES hub.core_pull (id),
  org_id     uuid        NOT NULL,
  repo_id    uuid        NOT NULL,
  number     integer     NOT NULL,
  counted    boolean     NOT NULL,
  state      text        NOT NULL,
  rank       smallint    NOT NULL,
  blockers   text[]      NOT NULL,
  next       text        NOT NULL,
  age_hours  smallint    NOT NULL CHECK (age_hours >= 0),
  release    boolean     NOT NULL,
  task_id    uuid,
  wg_id      uuid,
  person_id  uuid,
  created_at timestamptz NOT NULL,
  changed_at timestamptz NOT NULL,
  wgs        uuid[]      NOT NULL,
  work       jsonb       NOT NULL,
  outside    jsonb       NOT NULL,
  stored_at  timestamptz NOT NULL,
  CHECK ((task_id IS NULL) = (wg_id IS NULL) AND (task_id IS NULL) = (person_id IS NULL))
);
CREATE INDEX core_pull_shown_counted ON hub.core_pull_shown (org_id, created_at DESC, pull_id DESC) WHERE counted;

CREATE TABLE hub.core_pull_counted (
  org_id     uuid    PRIMARY KEY,
  repos      jsonb   NOT NULL,
  size       integer NOT NULL CHECK (size >= 0),
  uncounted  integer NOT NULL CHECK (uncounted BETWEEN 0 AND size),
  known      boolean NOT NULL,
  counted_at timestamptz
);
INSERT INTO hub.core_pull_counted (org_id, repos, size, uncounted, known)
  SELECT o.org_id,
    coalesce((SELECT jsonb_agg(jsonb_build_object('name', s.name, 'id', NULL, 'current', false) ORDER BY s.position)
      FROM unnest(o.repos) WITH ORDINALITY AS s(name, position)), '[]'::jsonb),
    cardinality(o.repos), cardinality(o.repos), false
  FROM hub.core_pull_overview o;

CREATE TABLE hub.core_pull_figure (
  id        bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id    uuid        NOT NULL,
  wg_id     uuid,
  person_id uuid,
  age       text        NOT NULL CHECK (age IN ('all', '24h', '3d', '7d')),
  kind      text        NOT NULL CHECK (kind IN ('all', 'feature', 'release')),
  name      text        NOT NULL CHECK (name IN ('open', 'state', 'next', 'repo', 'no_task')),
  key       text        NOT NULL,
  value     integer     NOT NULL CHECK (value >= 0),
  stored_at timestamptz NOT NULL,
  CHECK (person_id IS NULL OR wg_id IS NOT NULL),
  CONSTRAINT core_pull_figure_once UNIQUE NULLS NOT DISTINCT (org_id, wg_id, person_id, age, kind, name, key)
);

CREATE TABLE hub.core_pull_open_slot (
  org_id     uuid        NOT NULL,
  slot       timestamptz NOT NULL,
  state      text        NOT NULL CHECK (state IN ('complete', 'partial', 'missing')),
  state_aged text        NOT NULL CHECK (state_aged IN ('complete', 'partial', 'missing', 'absent')),
  PRIMARY KEY (org_id, slot),
  CHECK (state_aged = state OR (state = 'complete' AND state_aged = 'absent'))
);

CREATE TABLE hub.core_pull_open_point (
  id        bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id    uuid        NOT NULL,
  wg_id     uuid,
  person_id uuid,
  slot      timestamptz NOT NULL,
  open      integer     NOT NULL CHECK (open > 0),
  older_24h integer     CHECK (older_24h >= 0),
  older_3d  integer     CHECK (older_3d >= 0),
  older_7d  integer     CHECK (older_7d >= 0),
  CHECK (person_id IS NULL OR wg_id IS NOT NULL),
  CONSTRAINT core_pull_open_point_once UNIQUE NULLS NOT DISTINCT (org_id, wg_id, person_id, slot),
  FOREIGN KEY (org_id, slot) REFERENCES hub.core_pull_open_slot (org_id, slot)
);

CREATE TABLE hub.core_pull_open_window (
  org_id    uuid        NOT NULL,
  days      smallint    NOT NULL,
  age       text        NOT NULL CHECK (age IN ('all', '24h', '3d', '7d')),
  first_at  timestamptz NOT NULL,
  latest_at timestamptz NOT NULL,
  begins    timestamptz NOT NULL,
  ends      timestamptz NOT NULL,
  slots     integer     NOT NULL CHECK (slots >= 0),
  complete  integer     NOT NULL CHECK (complete >= 0),
  gaps      integer     NOT NULL CHECK (gaps >= 0),
  absent    integer     NOT NULL CHECK (absent >= 0),
  stale     boolean     NOT NULL,
  age_since timestamptz,
  PRIMARY KEY (org_id, days, age)
);

REVOKE ALL ON hub.core_pull_shown, hub.core_pull_counted, hub.core_pull_figure, hub.core_pull_open_slot,
  hub.core_pull_open_point, hub.core_pull_open_window FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_shown, hub.core_pull_counted, hub.core_pull_figure,
  hub.core_pull_open_window TO {writer};
GRANT SELECT, INSERT ON hub.core_pull_open_slot, hub.core_pull_open_point TO {writer};

CREATE TRIGGER core_pull_open_slot_no_change BEFORE UPDATE OR DELETE ON hub.core_pull_open_slot
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER core_pull_open_slot_no_truncate BEFORE TRUNCATE ON hub.core_pull_open_slot
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.core_pull_open_slot ENABLE ALWAYS TRIGGER core_pull_open_slot_no_change;
ALTER TABLE hub.core_pull_open_slot ENABLE ALWAYS TRIGGER core_pull_open_slot_no_truncate;
CREATE TRIGGER core_pull_open_point_no_change BEFORE UPDATE OR DELETE ON hub.core_pull_open_point
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER core_pull_open_point_no_truncate BEFORE TRUNCATE ON hub.core_pull_open_point
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.core_pull_open_point ENABLE ALWAYS TRIGGER core_pull_open_point_no_change;
ALTER TABLE hub.core_pull_open_point ENABLE ALWAYS TRIGGER core_pull_open_point_no_truncate;
