-- 20261222222426_work_placement: A work VM placed on any eligible device: the record of its placements (ML-18, ADR-1774 V1)
-- requires: 20261210092540_row_history
-- requires: 20261217193407_work_start_queue
-- requires: 20261218034512_work_start_reason
-- requires: 20261219103000_run_placement
-- requires: 20261222201830_launcher_orders
-- requires: 20261222210500_audit_wait_ci_placement
--
-- ML-18 of docs/platform/runner-host-inventory.md, second part (ADR-1774 V1, V3 and V4, ADR-2020 D-2020-13): behind
-- the switch `work_vm_anywhere` a work start of kind `work` - the work VM and the browser VM of a session - is placed on
-- any eligible device with room (`agent_hub.workplace.store`), the session's own device one candidate among the others.
--
-- `hub.work_placement` holds one row per placement of a ticket of `hub.work_start` on a device, never deleted (rule
-- E-66): `placed` until the target obtained the VM (`accepted`), `running` while the VM lives, then `ended` (the target
-- deleted it), `refused` (its physical check), `lost` (its lease ran out) or `cancelled` (the source gave it up, or the
-- hub once the source was gone). At most one placement of a ticket lives (`work_placement_live`); a ticket's
-- placements are read by `work_placement_ticket`, a target's live ones by `work_placement_target`. Its history keeps
-- every change of `state` (`hub.row_history`, selected by the session).
--
-- A grant of a work start of the kind `work` may now name another device than its caller: the placement's target,
-- whose RAM and disk the grant books there like every grant. The check of 20261219103000_run_placement admitted that
-- only for the kind `run`; this one admits every kind but `ci`, so the placed test runs keep it and a later kind that
-- is placed the same way does too. The reason check is the one of 20261219103000_run_placement again, unchanged: its
-- `ineligible` now also names a work VM no device may take.
--
-- No report and no cancel of a placement waits for the global audit lock (ADR-1191): the write log's first rows of
-- `POST /v1/device/work-placements/report` and `POST /v1/device/work-placements/cancel` are appended at once while the
-- lock is free, else stored in `hub.audit_read_wait` to wait for their place (`readwait.WORK_PLACEMENT_ROUTES`). The
-- check of that table admits them here: exactly the check of 20261222210500_audit_wait_ci_placement (ML-20) plus
-- these two routes, added NOT VALID like the earlier widenings (it only widens).
--
-- The previous hub code runs on this schema unchanged: it never names the table, writes grants on another device only
-- for the kind `run`, which the relaxed check still admits, and no waiting row of these routes. Only metadata; the
-- session's calls and its workspace pass between the devices as sealed records on their sockets and are kept nowhere
-- (rule E-67).

CREATE TABLE hub.work_placement (
  id uuid PRIMARY KEY,
  work_start bigint NOT NULL REFERENCES hub.work_start(seq),
  session_id uuid NOT NULL REFERENCES hub.session(id),
  task_id uuid NOT NULL REFERENCES hub.task(id),
  source uuid NOT NULL REFERENCES hub.device(id),
  target uuid NOT NULL REFERENCES hub.device(id),
  cpus integer NOT NULL CHECK (cpus BETWEEN 1 AND 64),
  memory_mib integer NOT NULL CHECK (memory_mib > 0),
  disk_mib integer NOT NULL CHECK (disk_mib > 0),
  state text NOT NULL CHECK (state IN ('placed', 'accepted', 'running', 'ended', 'refused', 'lost', 'cancelled')),
  reason text CHECK (reason ~ '^[a-z][a-z0-9_]*$' AND char_length(reason) <= 64),
  created_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  accepted_at timestamptz,
  started_at timestamptz,
  ended_at timestamptz,
  CHECK ((state IN ('placed', 'accepted', 'running')) = (ended_at IS NULL)),
  CHECK (state <> 'running' OR started_at IS NOT NULL)
);
CREATE UNIQUE INDEX work_placement_live ON hub.work_placement (work_start)
  WHERE state IN ('placed', 'accepted', 'running');
CREATE INDEX work_placement_ticket ON hub.work_placement (work_start, created_at);
CREATE INDEX work_placement_target ON hub.work_placement (target, created_at)
  WHERE state IN ('placed', 'accepted', 'running');
REVOKE ALL ON hub.work_placement FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.work_placement TO {writer};

CREATE TRIGGER work_placement_history AFTER UPDATE ON hub.work_placement
  FOR EACH ROW WHEN (OLD.state IS DISTINCT FROM NEW.state)
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'id', '', 'state', '');

ALTER TABLE hub.work_start DROP CONSTRAINT work_start_check;
ALTER TABLE hub.work_start ADD CONSTRAINT work_start_check CHECK (
  target IS NULL OR (closed_at IS NULL AND (target = caller OR kind <> 'ci'))
);
-- `ineligible`: no device of the workgroup may take the placed work VM now (the feature, the keys, the class); the
-- ticket is judged again every retry
ALTER TABLE hub.work_start DROP CONSTRAINT work_start_reason_check;
ALTER TABLE hub.work_start ADD CONSTRAINT work_start_reason_check
  CHECK (reason IN ('turn','busy','disk','moving','refused','ineligible'));

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN ('audit.repeat', 'org.pull_overview', 'github.head_read_installation', 'device.launcher_order')
    OR (
      action IN ('request.write', 'request.refused')
      AND (
        (detail->>'method' = 'PUT'
          AND detail->>'route' IN ('/v1/orgs/{org}/pull-overview', '/v1/github-identities/{id}/head-read-installation'))
        OR (detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/launcher/orders/{id}/result', '/v1/device/launcher/report'))
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/device/ci-placements',
            '/v1/device/ci-placements/room',
            '/v1/device/ci-placements/poll',
            '/v1/device/ci-placements/cancel',
            '/v1/device/ci-placements/report'
          )
        )
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/work-placements/report', '/v1/device/work-placements/cancel')
        )
      )
    ) IS TRUE
  ) NOT VALID;
