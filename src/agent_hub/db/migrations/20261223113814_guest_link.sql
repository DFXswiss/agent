-- 20261223113814_guest_link: The guest's own link to the hub: one row per work VM with its single-use enrollment code, its key and its newest health report (ML-06, ADR-2020 D-2020-9)
-- requires: 20261210092540_row_history
-- requires: 20261222222426_work_placement
--
-- Package ML-06 of docs/platform/runner-host-inventory.md, first part (ADR-2020 D-2020-7 and D-2020-9,
-- contracts/changes/ML-06.md): behind the switch `guest_hub_link` the guest of a work VM speaks to the hub itself
-- (`agent_hub.guestlink`). The device asks the hub for a link of a work VM it started (`POST /v1/device/guest-links`)
-- and hands the single-use enrollment code to the VM once; the VM creates its own Ed25519 key, signs in with the code
-- (`POST /v1/guest/enroll`) and then reports its health with that key (`POST /v1/guest/health`); the device reads the
-- state of its links (`GET /v1/device/guest-links`) instead of asking every VM itself every 30 seconds.
--
-- `hub.guest_link` holds one row per link, never deleted (rule E-66). `enroll_hash` is the SHA-256 of the enrollment
-- code, never the code; the code signs in once (`enrolled_at`) and only before `enroll_expires_at`, a few minutes after
-- the link was made. `public_key` is the guest's own key, created in the VM and ending with it: it shows only that the
-- reports come from that VM (A25 point 2). `seq` is the newest sequence number of the guest's reports, so a report is
-- taken once. The newest report is kept in the row (`heard_at`, `uptime_s`, `jobs_running`, `helper_ok`): the moving
-- figures the next report carries again, so the history keeps only the enrollment (`hub.row_history`, the code's hash
-- left out); no content of the VM is stored (rule E-67). `seen_at` is the newest of the creation and the last report;
-- a device's recent links are read by `guest_link_seen`, the links it made lately are counted by `guest_link_made`, a
-- code is found by its unique index, a report by the primary key.
--
-- A link ends with its VM (D-2020-9): `ended_at` and `end_reason` are set once - `deleted` when the device deleted the
-- VM (`POST /v1/device/guest-links/end`), `superseded` when a newer link of the same VM of the device signed in. A link
-- older than the longest life the hub allows a link (`store.LINK_AGE_MAX`) counts as ended by its age, which needs no
-- write. The row stays; a report of an ended link is refused and refreshes nothing. The live links of one VM of a device
-- are read by `guest_link_vm`. The history keeps the enrollment and the end.
--
-- No request waits for the global audit lock (ADR-1191): the routes write no audit row of their own (their record is
-- this table, `agent_hub.audit.generic_routes`), and the write log's first rows of the three `POST` routes are
-- appended at once while the lock is free, else stored in `hub.audit_read_wait` to wait for their place
-- (`readwait.GUEST_LINK_ROUTES`), and so does the end route's. The check of that table admits them here: exactly the
-- check of 20261222222426_work_placement (ML-18) plus these four routes, added NOT VALID like the earlier widenings (it
-- only widens).
--
-- The previous hub code runs on this schema unchanged: it never names the table and writes no such waiting row; after
-- a rollback such a row waits for a release that knows it.

CREATE TABLE hub.guest_link (
  id uuid PRIMARY KEY,
  device_id uuid NOT NULL REFERENCES hub.device(id),
  vm_kind text NOT NULL CHECK (vm_kind IN ('work')),
  vm_id text NOT NULL CHECK (vm_id ~ '^wvm-[0-9a-f]{8}$'),
  enroll_hash bytea NOT NULL CHECK (octet_length(enroll_hash) = 32),
  enroll_expires_at timestamptz NOT NULL,
  public_key bytea CHECK (octet_length(public_key) = 32),
  created_at timestamptz NOT NULL,
  enrolled_at timestamptz,
  seen_at timestamptz NOT NULL,
  seq bigint NOT NULL DEFAULT 0 CHECK (seq >= 0),
  heard_at timestamptz,
  uptime_s bigint CHECK (uptime_s >= 0),
  jobs_running integer CHECK (jobs_running BETWEEN 0 AND 50),
  helper_ok boolean,
  ended_at timestamptz,
  end_reason text CHECK (end_reason IN ('deleted', 'superseded')),
  CHECK (enroll_expires_at > created_at),
  CHECK ((ended_at IS NULL) = (end_reason IS NULL)),
  CHECK ((public_key IS NULL) = (enrolled_at IS NULL)),
  CHECK (heard_at IS NULL OR enrolled_at IS NOT NULL),
  CHECK ((heard_at IS NULL) = (uptime_s IS NULL) AND (heard_at IS NULL) = (jobs_running IS NULL)
    AND (heard_at IS NULL) = (helper_ok IS NULL)),
  CHECK ((heard_at IS NULL) = (seq = 0))
);
CREATE UNIQUE INDEX guest_link_enroll ON hub.guest_link (enroll_hash);
CREATE INDEX guest_link_seen ON hub.guest_link (device_id, seen_at);
CREATE INDEX guest_link_made ON hub.guest_link (device_id, created_at);
CREATE INDEX guest_link_vm ON hub.guest_link (device_id, vm_id) WHERE ended_at IS NULL;
REVOKE ALL ON hub.guest_link FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.guest_link TO {writer};

CREATE TRIGGER guest_link_history AFTER UPDATE ON hub.guest_link
  FOR EACH ROW WHEN ((OLD.enrolled_at IS DISTINCT FROM NEW.enrolled_at) OR (OLD.ended_at IS DISTINCT FROM NEW.ended_at))
  EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'id', 'enroll_hash', 'enrolled_at,ended_at,end_reason', '');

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
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/device/guest-links',
            '/v1/device/guest-links/end',
            '/v1/guest/enroll',
            '/v1/guest/health'
          )
        )
      )
    ) IS TRUE
  ) NOT VALID;
