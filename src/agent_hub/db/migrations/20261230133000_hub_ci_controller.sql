-- 20261230133000_hub_ci_controller: the CI controller of the hub and its queue (ADR-1316 P11a and P11b)
-- requires: 20261222190103_ci_placement
-- requires: 20261230054312_ci_start_past_review
--
-- The hub follows the pull requests whose checks the platform runs itself (`agent_hub.cicontrol`), as the service
-- `agent-ci` of one device did:
--
-- - `hub.ci_controller` is one row: when a device's CI controller last asked the hub for its starts (`heard_at`), when
--   the hub last looked while it waited (`seen_at`: the time it was down itself is no silence of the controller) and
--   whether the hub leads (`leading`). The row begins with the time of this migration, so a hub that starts on it waits
--   for a controller that still runs.
-- - `hub.ci_head` is one row per head the hub checks under one definition (`digest`, of `.agent/ci.json` on the base):
--   who bears it, and what stands on GitHub of its aggregate status (`posted`). `settled_at` says that its last status is
--   written, or that none is due.
-- - `hub.ci_check` is one row per run of a light check of a head (`n` counts the runs of a name; the newest one counts). The
--   command is the definition's, from the base branch; the code of the head never reaches the hub: `url` is GitHub's
--   short-lived download link, which only the device that carries the check gets and which the hub empties when the check
--   ended.
--
-- `hub.ci_placement` takes such a run beside those a device's controller hands over: a row with `check_id` has no source
-- device, no ticket and nothing sealed, and its `result` is the metadata the hub needs. `priority` orders the queue
-- (0 a release, 1 a repair of the base branch, 2 every other).
--
-- `hub.ci_start.by_hub`: the hub ended the start itself, so no device is named.
--
-- The hub deletes no row (rule E-66) and keeps every overwritten one without the link. The history of `ci_placement`
-- also keeps `refused`, which a check of the hub's own queue empties when no other device takes it. Additive: the previous hub code
-- reads none of the new tables, and the hub writes no placement of its own before a device's controller has been silent.

CREATE TABLE hub.ci_controller (
  id        smallint    PRIMARY KEY CHECK (id = 1),
  heard_at  timestamptz NOT NULL,
  seen_at   timestamptz NOT NULL,
  leading   boolean     NOT NULL DEFAULT false
);
INSERT INTO hub.ci_controller (id, heard_at, seen_at) VALUES (1, now(), now());

CREATE TABLE hub.ci_head (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  repo_id     uuid        NOT NULL REFERENCES hub.core_repo (id),
  number      integer     NOT NULL CHECK (number > 0),
  head_sha    text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  base        text        NOT NULL CHECK (length(base) BETWEEN 1 AND 255),
  digest      text        NOT NULL CHECK (digest ~ '^[0-9a-f]{{12}}$'),
  wg_id       uuid        NOT NULL,
  task_id     uuid        NOT NULL,
  session_id  uuid        NOT NULL REFERENCES hub.session (id) ON DELETE RESTRICT,
  priority    smallint    NOT NULL CHECK (priority BETWEEN 0 AND 2),
  -- why the definition does not fit; such a head has no check
  invalid     text        CHECK (length(invalid) BETWEEN 1 AND 140),
  state       text        NOT NULL CHECK (state IN ('open', 'ended')),
  reason      text        CHECK (reason IN ('superseded', 'closed', 'definition')),
  posted      text        CHECK (length(posted) <= 400),
  post_after  timestamptz NOT NULL,
  settled_at  timestamptz,
  created_at  timestamptz NOT NULL,
  ended_at    timestamptz,
  CHECK ((state = 'open') = (ended_at IS NULL)),
  CHECK ((state = 'open') = (reason IS NULL))
);
-- one open row per head of a pull request, and the open heads each pass follows
CREATE UNIQUE INDEX ci_head_open ON hub.ci_head (repo_id, number) WHERE state = 'open';
-- the heads whose status may still be due
CREATE INDEX ci_head_unsettled ON hub.ci_head (post_after, id) WHERE settled_at IS NULL;

CREATE TABLE hub.ci_check (
  id               uuid        PRIMARY KEY,
  head_id          uuid        NOT NULL REFERENCES hub.ci_head (id),
  org_id           uuid        NOT NULL,
  name             text        NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9_-]{{0,39}}$'),
  place            smallint    NOT NULL CHECK (place BETWEEN 0 AND 19),
  command          text        NOT NULL CHECK (length(command) BETWEEN 1 AND 4096),
  cwd              text        NOT NULL CHECK (length(cwd) BETWEEN 1 AND 255),
  cpus             integer     NOT NULL CHECK (cpus BETWEEN 1 AND 64),
  timeout_seconds  integer     NOT NULL CHECK (timeout_seconds BETWEEN 60 AND 5280),
  n                integer     NOT NULL CHECK (n > 0),
  attempt          integer     NOT NULL CHECK (attempt > 0),
  -- it waits for the Review 1 of its head
  held             boolean     NOT NULL,
  state            text        NOT NULL CHECK (state IN ('queued', 'running', 'passed', 'failed', 'timed_out',
                                                         'cancelled', 'error')),
  reason           text        CHECK (reason ~ '^[a-z][a-z0-9_]{{0,63}}$'),
  not_before       timestamptz NOT NULL,
  counts           jsonb       CHECK (length(counts::text) <= 400),
  exit_code        integer,
  duration_ms      bigint      CHECK (duration_ms >= 0),
  url              text        CHECK (length(url) BETWEEN 1 AND 4096),
  url_at           timestamptz,
  posted           text        CHECK (length(posted) <= 400),
  created_at       timestamptz NOT NULL,
  started_at       timestamptz,
  ended_at         timestamptz,
  UNIQUE (head_id, name, n),
  CHECK ((url IS NULL) = (url_at IS NULL)),
  CHECK ((state IN ('queued', 'running')) = (ended_at IS NULL))
);
CREATE INDEX ci_check_open ON hub.ci_check (head_id) WHERE state IN ('queued', 'running');

CREATE TRIGGER ci_controller_history AFTER UPDATE OR DELETE ON hub.ci_controller
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('hub', '', 'id', '', '', '', 'heard_at,seen_at');
CREATE TRIGGER ci_head_history AFTER UPDATE OR DELETE ON hub.ci_head
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'post_after');
CREATE TRIGGER ci_check_history AFTER UPDATE OR DELETE ON hub.ci_check
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', 'url', '', '', 'url,url_at');

REVOKE ALL ON hub.ci_controller, hub.ci_head, hub.ci_check FROM PUBLIC;
GRANT SELECT, UPDATE ON hub.ci_controller TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.ci_head, hub.ci_check TO {writer};

ALTER TABLE hub.ci_placement
  ALTER COLUMN source_id DROP NOT NULL,
  ALTER COLUMN ticket DROP NOT NULL,
  ALTER COLUMN epoch DROP NOT NULL,
  ALTER COLUMN order_sealed DROP NOT NULL,
  ADD COLUMN check_id uuid REFERENCES hub.ci_check (id),
  ADD COLUMN priority smallint NOT NULL DEFAULT 2,
  ADD COLUMN result jsonb;
ALTER TABLE hub.ci_placement ADD CONSTRAINT ci_placement_ordered_by CHECK (
  CASE WHEN check_id IS NULL
    THEN source_id IS NOT NULL AND ticket IS NOT NULL AND epoch IS NOT NULL AND order_sealed IS NOT NULL
      AND result IS NULL
    ELSE source_id IS NULL AND ticket IS NULL AND epoch IS NULL AND order_sealed IS NULL AND result_sealed IS NULL
  END
) NOT VALID;
ALTER TABLE hub.ci_placement ADD CONSTRAINT ci_placement_result CHECK (length(result::text) <= 2000) NOT VALID;
CREATE UNIQUE INDEX ci_placement_check ON hub.ci_placement (check_id) WHERE check_id IS NOT NULL;
DROP TRIGGER ci_placement_history ON hub.ci_placement;
CREATE TRIGGER ci_placement_history AFTER UPDATE ON hub.ci_placement
  FOR EACH ROW WHEN (OLD.target_id IS DISTINCT FROM NEW.target_id OR OLD.state IS DISTINCT FROM NEW.state
    OR OLD.cancel IS DISTINCT FROM NEW.cancel OR OLD.started_at IS DISTINCT FROM NEW.started_at
    OR OLD.placed_at IS DISTINCT FROM NEW.placed_at OR OLD.memory_mib IS DISTINCT FROM NEW.memory_mib
    OR OLD.refused IS DISTINCT FROM NEW.refused)
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'id', '',
    'target_id,state,cancel,started_at,placed_at,memory_mib,refused', '');

ALTER TABLE hub.ci_start ADD COLUMN by_hub boolean NOT NULL DEFAULT false;
ALTER TABLE hub.ci_start DROP CONSTRAINT ci_start_check1;
ALTER TABLE hub.ci_start ADD CONSTRAINT ci_start_check1
  CHECK ((state IN ('taken', 'refused')) = (device_id IS NOT NULL OR by_hub)) NOT VALID;
