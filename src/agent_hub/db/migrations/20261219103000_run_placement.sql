-- 20261219103000_run_placement: A test VM the hub places on another device than its session's (rule E-92, ADR-1774, ADR-1776)
-- requires: 20261218034512_work_start_reason
--
-- ADR-1774 gaps V2 and V3. Until now a grant of `hub.work_start` could only name its caller (`target = caller`): a work
-- start never went to another device than the session's except by moving the whole session (ADR-631). A start of kind
-- `run` (`test.run`) is placed by itself on the least loaded eligible device (`agent_hub.runplace.admit`): the grant
-- names that device, which books its RAM like every grant (`agent_hub.capacity.room.booked_mib`), and one row of
-- `hub.run_placement` records each attempt with its target, its state and its lease. A refusal or a lost target ends
-- only that attempt; the next poll of the source places the start again, the refused device left out.
--
-- Only metadata: the IDs, the devices, the size, the states and their times. The order, the workspace parts and the
-- result pass the hub's in-memory relay (`agent_hub.runplace.relay`) as ciphertext and are never written to a table
-- (rule E-67). The hub deletes no row (E-66): `run_placement` has no DELETE grant, and a history trigger keeps every
-- change of `state` and `target`'s lease end in `hub.row_history`.
--
-- The previous hub code runs on this schema: it writes only kinds `work` and `ci` with `target = caller`, which the
-- relaxed check still admits, and it never reads `hub.run_placement`.

ALTER TABLE hub.work_start DROP CONSTRAINT work_start_kind_check;
ALTER TABLE hub.work_start ADD CONSTRAINT work_start_kind_check CHECK (kind IN ('work','ci','run'));
-- a grant may name another device than its caller only for a start of kind `run`, and never once closed
ALTER TABLE hub.work_start DROP CONSTRAINT work_start_check;
ALTER TABLE hub.work_start ADD CONSTRAINT work_start_check CHECK (
  target IS NULL OR (closed_at IS NULL AND (target = caller OR kind = 'run'))
);
ALTER TABLE hub.work_start ADD COLUMN operation_id uuid;
ALTER TABLE hub.work_start ADD CONSTRAINT work_start_run_operation CHECK ((kind = 'run') = (operation_id IS NOT NULL))
  NOT VALID;

CREATE TABLE hub.run_placement (
  id uuid PRIMARY KEY,
  work_start bigint NOT NULL REFERENCES hub.work_start(seq),
  operation_id uuid NOT NULL,
  session_id uuid NOT NULL REFERENCES hub.session(id),
  task_id uuid NOT NULL REFERENCES hub.task(id),
  source uuid NOT NULL REFERENCES hub.device(id),
  target uuid NOT NULL REFERENCES hub.device(id),
  cpus integer NOT NULL CHECK (cpus BETWEEN 1 AND 64),
  memory_mib integer NOT NULL CHECK (memory_mib BETWEEN 1 AND 1048576),
  disk_mib integer NOT NULL CHECK (disk_mib BETWEEN 1 AND 104857600),
  state text NOT NULL CHECK (state IN ('placed','accepted','running','ended','refused','lost','cancelled')),
  reason text CHECK (reason IS NULL OR reason ~ '^[a-z][a-z0-9_]{0,63}$'),
  start_token text CHECK (start_token IS NULL OR start_token ~ '^[0-9a-f]{32}$'),
  outcome text CHECK (outcome IS NULL OR outcome IN ('passed','failed','error','timed_out','cancelled')),
  created_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  accepted_at timestamptz,
  started_at timestamptz,
  ended_at timestamptz,
  CHECK (target <> source),
  CHECK ((state IN ('placed','accepted','running')) = (ended_at IS NULL)),
  CHECK (state <> 'running' OR started_at IS NOT NULL),
  CHECK (start_token IS NULL OR started_at IS NOT NULL)
);
-- one live attempt per start: a second placement of the same ticket waits until the first one ended
CREATE UNIQUE INDEX run_placement_live ON hub.run_placement(work_start) WHERE state IN ('placed','accepted','running');
CREATE INDEX run_placement_target ON hub.run_placement(target, expires_at) WHERE state IN ('placed','accepted','running');
CREATE INDEX run_placement_source ON hub.run_placement(source) WHERE state IN ('placed','accepted','running');
CREATE INDEX run_placement_ticket ON hub.run_placement(work_start, target);
CREATE INDEX run_placement_session ON hub.run_placement(session_id, created_at);
REVOKE ALL ON hub.run_placement FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.run_placement TO {writer};

CREATE TRIGGER run_placement_history AFTER UPDATE ON hub.run_placement
  FOR EACH ROW WHEN (OLD.state IS DISTINCT FROM NEW.state OR OLD.target IS DISTINCT FROM NEW.target)
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'id', '', 'state,target', '');
