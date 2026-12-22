-- 20261222201830_launcher_orders: The hub's order queue per device and the newest report of the minimal VM launcher (ADR-2020, ML-03)
-- requires: 20261210092540_row_history
-- requires: 20261221113000_audit_wait_head_read
--
-- ADR-2020 section 4 and package ML-03 of docs/platform/runner-host-inventory.md (contracts/changes/ML-03.md): the
-- launcher on the macOS of a runner device fetches the hub's orders (`start`, `stop`, `delete` of a Lima VM or of an
-- image), posts the result of each by its ID and reports every 15 seconds; the routes are behind the switch
-- `vm_launcher` (`agent_hub.launcher`). No producer queues an order yet, so both tables stay empty until ML-09.
--
-- `hub.launcher_order` holds one row per order, never deleted (rule E-66): `queued` until the device posts its result
-- (`done`, `failed` with a closed fault and the bounded tail of the error) or the job `launcher.expire` ends it
-- `expired`. The order's ID is its idempotency key: a repeated result changes nothing. `spec` is the order's
-- parameters without the boot data; `boot` (the VM's cloud-init user data with its single-use enrollment code,
-- D-2020-9) exists only while a start is queued and is cleared when the order ends, so the hub keeps no such code past
-- the order; the history trigger excludes it and the export carries none (`agent_hub.backup.tables`). The open orders
-- of a device are read by `launcher_order_queued` and the sweep by `launcher_order_expiry`, each one probe.
--
-- `hub.launcher_report` holds the newest report of each device, replaced by the next one (an upsert every 15 s). The
-- history keeps what a report replaces only where it changes the state of the device (the launcher's version, its
-- instances with their states, its images and its newest evidence snapshot of D-2020-17), never the moving figures of
-- capacity and health, which the next report carries again; the trigger fires only for a change of these columns, so
-- the regular report calls no trigger function (ADR-1191).
--
-- No request and no job of the launcher waits for the global audit lock (ADR-1191): the rows `device.launcher_order`
-- and the write log's first rows of `POST /v1/device/launcher/orders/{id}/result` and `POST /v1/device/launcher/report`
-- are appended at once while the lock is free, else stored in `hub.audit_read_wait` to wait for their place
-- (`agent_hub.audit.readwait.record_targeted`, `readwait.LAUNCHER_ROUTES`); the check of that table admits them here,
-- added NOT VALID like the earlier widenings (it only widens). The index of their order per target is
-- 20261222201831_audit_wait_open_target.
--
-- The previous hub code runs on this schema unchanged: it never names these tables and writes no such waiting row;
-- after a rollback such a row waits for a release that knows it.

CREATE TABLE hub.launcher_order (
  id uuid PRIMARY KEY,
  device_id uuid NOT NULL REFERENCES hub.device(id),
  kind text NOT NULL CHECK (kind IN ('start', 'stop', 'delete')),
  spec jsonb NOT NULL CHECK (jsonb_typeof(spec) = 'object' AND octet_length(spec::text) <= 4096),
  boot bytea CHECK (octet_length(boot) <= 16384),
  state text NOT NULL CHECK (state IN ('queued', 'done', 'failed', 'expired')),
  created_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  ended_at timestamptz,
  fault text CHECK (fault ~ '^[a-z][a-z_]{0,31}$'),
  tail text CHECK (char_length(tail) <= 2048),
  CHECK (expires_at > created_at),
  CHECK ((state = 'queued') = (ended_at IS NULL)),
  CHECK (boot IS NULL OR (kind = 'start' AND state = 'queued')),
  CHECK ((fault IS NOT NULL) = (state = 'failed')),
  CHECK (tail IS NULL OR state = 'failed')
);
CREATE INDEX launcher_order_queued ON hub.launcher_order (device_id, created_at) WHERE state = 'queued';
CREATE INDEX launcher_order_expiry ON hub.launcher_order (expires_at) WHERE state = 'queued';
REVOKE ALL ON hub.launcher_order FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.launcher_order TO {writer};

CREATE TRIGGER launcher_order_history AFTER UPDATE ON hub.launcher_order
  FOR EACH ROW WHEN (OLD.state IS DISTINCT FROM NEW.state)
  EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'id', 'boot', 'state', '');

CREATE TABLE hub.launcher_report (
  device_id uuid PRIMARY KEY REFERENCES hub.device(id),
  received_at timestamptz NOT NULL,
  measured_at timestamptz NOT NULL,
  version text NOT NULL CHECK (version ~ '^[0-9]{1,4}[.][0-9]{1,4}[.][0-9]{1,4}$'),
  uptime_s bigint NOT NULL CHECK (uptime_s >= 0),
  instances jsonb NOT NULL CHECK (jsonb_typeof(instances) = 'array'),
  images jsonb NOT NULL CHECK (jsonb_typeof(images) = 'array'),
  capacity jsonb NOT NULL CHECK (jsonb_typeof(capacity) = 'object'),
  health jsonb NOT NULL CHECK (jsonb_typeof(health) = 'object'),
  running jsonb NOT NULL CHECK (jsonb_typeof(running) = 'array'),
  evidence jsonb CHECK (jsonb_typeof(evidence) = 'object'),
  evidence_at timestamptz,
  CHECK ((evidence IS NULL) = (evidence_at IS NULL))
);
REVOKE ALL ON hub.launcher_report FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.launcher_report TO {writer};

CREATE TRIGGER launcher_report_history AFTER UPDATE ON hub.launcher_report
  FOR EACH ROW WHEN ((OLD.version IS DISTINCT FROM NEW.version) OR (OLD.instances IS DISTINCT FROM NEW.instances)
    OR (OLD.images IS DISTINCT FROM NEW.images) OR (OLD.evidence IS DISTINCT FROM NEW.evidence))
  EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'device_id', '', 'version,instances,images,evidence', '');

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
      )
    ) IS TRUE
  ) NOT VALID;
