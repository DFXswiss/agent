-- 20261223114500_vm_images: The images of the VMs built once by the hub's order and kept by their digest (ADR-2020 D-2020-8, ML-05)
-- requires: 20261210092540_row_history
-- requires: 20261222201830_launcher_orders
-- requires: 20261222222426_work_placement
-- requires: 20261223113814_guest_link
--
-- ADR-2020 D-2020-8 and package ML-05 of docs/platform/runner-host-inventory.md (contracts/changes/ML-05.md): an image
-- of the VMs (the golden of the session VMs, the image of the work VMs) is built once, in a build VM the hub places on
-- an eligible runner device, kept by a central executor and fetched by every device by its address and SHA-256, so a new
-- pinned program in the image needs a new image and no update of the devices. The routes and the job are behind the
-- switch `central_images` (`agent_hub.images`).
--
-- `hub.vm_image_build` holds one row per build an operator ordered (`POST /v1/platform/image-builds`), never deleted
-- (rule E-66): `waiting` until the job `images.loop` places it (a device, the executor that keeps the image), `placed`,
-- `started` and `built` (the SHA-256 and size the device reported) as the device reports, then `published` once the
-- executor reported that it keeps exactly that image, else `failed` with a closed reason or `superseded` by a newer
-- order of its kind before it was placed. A build that lost its device or its executor goes back to `waiting`, at most
-- four placements in all. One build of a kind and commit lives at a time (`vm_image_build_commit`); the waiting builds
-- the placement tried longest ago are read by `vm_image_build_waiting`, those of a kind an order supersedes by
-- `vm_image_build_kind_waiting`, the live ones the job checked longest ago by
-- `vm_image_build_live` (`checked_at`, the time of that try or check), a device's and an executor's by
-- `vm_image_build_device` and `vm_image_build_executor` (also the placement's admission), and the operator's list by
-- `vm_image_build_newest`. While the switch is on, the scheduler's occupancy counts the live builds of a device through
-- `vm_image_build_device` (ADR-1452). `ordinal` is the build's place in the orders of its kind, one more than every
-- earlier order of the kind, written under the kind's order lock (`vm_image_build_ordinal`, unique per kind).
--
-- `hub.vm_image` holds one row per published image, by its SHA-256, never deleted: the image itself lies with the
-- executor, never in the hub's database (D-2020-8); the row holds its kind, size, build, commit and executor, its
-- build's `ordinal` (the images of a kind rank by the order of their builds, not by when they were published) and,
-- once retired, `retired_at` (all but the two newest of a kind; a device deletes a retired image it holds). The newest
-- images of a kind that are not retired are read by `vm_image_current`, the retired ones by
-- `vm_image_retired`, the operator's newest list by `vm_image_newest`, each in the order of its query. `disk_mib` of
-- a build is the disk its placement admitted on its device (NULL while it waits; `bigint`, as the clone size of a
-- class reaches the hub's largest count, 2^53 - 1 MiB), `started_at` the time its device
-- reported the build VM started (NULL until then and after it goes back to waiting): the hub's disk reservations count
-- the disk of a live build that has not started whole, and of a started one until the device's measurement after its
-- start holds it (`agent_hub.scheduler.diskroom.IMAGE_RESERVED_SQL`). `memory_mib` of a build is the RAM its placement
-- admitted on its device (NULL while it waits; `bigint` like `disk_mib`): while the switch is on, every admission of
-- RAM (`agent_hub.capacity.room.has_room`) counts it until the device reported the build VM started and then a
-- heartbeat (`hub.device_presence.last_heartbeat_at`) after that start, as a child placed there (the same statement). A waiting
-- build's `reason` may also say why it waits (`unmeasured_disk`, `agent_hub.images.store.UNMEASURED_DISK`); after a
-- device's `refused` the build keeps that device, and every refusal of the build appends its device to `refused` and
-- its time to `refused_at` (the same position, at most four: one per placement), which no later try or placement
-- moves or clears: the placement leaves out every device whose refusal lies within the hold of a refusal
-- (`agent_hub.centralbuilds.store.refusal_hold`, ADR-1774 section 1 point 4), as the central builds leave out every
-- device that refused within it, so a refusal never keeps the build from its only eligible device for good.
--
-- `launcher_order_image_delete` and `launcher_order_image_start` on `hub.launcher_order` (the launcher's delete and
-- start orders of a device by image, with the time each ended): the job asks whether a delete of an image a device's
-- launcher report names, or a start of it, ended after that report's evidence, one probe each
-- (`agent_hub.images.store._HOLDERS`, again under the device's queue lock in `_NEEDED`), so an unchanged report gives
-- one delete and no more, only a report evidenced after that delete ended gives another, and no delete follows a start
-- that may still run before a later report; a device's read leaves such an image out of its retired list by the same
-- probe of the start (`_VIEW_IMAGES`).
--
-- `hub.vm_image_executor` holds one row per central executor the job last verified as a keeper of images (a valid
-- central certificate by the verified platform log, the feature `central.images` announced), with the time of that
-- verification; each pass of the job moves `verified_at` of every executor it verifies and deletes the rows of the
-- others, so the table holds at most the executors of the last pass. The routes
-- read only the executors verified within the freshness bound, newest first and bounded, through
-- `vm_image_executor_verified`, and never verify a certificate or the platform log themselves (ADR-1191).
--
-- The tables are hub-wide like the central builds of ADR-538 section 4c: no foreign key to a task or a device (the hub
-- checks the task when the build is ordered and names only devices it chose), so every export carries them whole
-- (`agent_hub.backup.tables`). The builds and the images keep every change of their state in `hub.row_history`: no
-- route and no job writes an audit row of its own for them (`agent_hub.audit.generic_routes`); the executors' table is
-- derived from tables that keep their own changes and keeps none (`agent_hub.storage.history.EXEMPT`).
--
-- No report and no order waits for the global audit lock (ADR-1191): the write log's first rows of
-- `POST /v1/device/image-builds/{id}/report` and `POST /v1/platform/image-builds` are appended at once while the lock is
-- free, else stored in `hub.audit_read_wait` to wait for their place (`readwait.IMAGE_ROUTES`). The check of that table
-- admits them here: exactly the check of 20261223113814_guest_link plus these two routes, added NOT VALID like the
-- earlier widenings (it only widens).
--
-- The previous hub code runs on this schema unchanged: it never names the three tables and writes no waiting row of
-- these routes.

CREATE TABLE hub.vm_image_build (
  id uuid PRIMARY KEY,
  kind text NOT NULL CHECK (kind IN ('golden', 'work')),
  source_commit text NOT NULL CHECK (source_commit ~ '^[0-9a-f]{40}$'),
  task_id uuid NOT NULL,
  cpus integer NOT NULL CHECK (cpus BETWEEN 1 AND 64),
  timeout_seconds integer NOT NULL CHECK (timeout_seconds BETWEEN 60 AND 21600),
  max_bytes bigint NOT NULL CHECK (max_bytes BETWEEN 1048576 AND 68719476736),
  state text NOT NULL CHECK (state IN ('waiting', 'placed', 'started', 'built', 'published', 'failed', 'superseded')),
  reason text CHECK (reason ~ '^[a-z][a-z0-9_]{0,31}$'),
  device_id uuid,
  executor_id uuid,
  placements integer NOT NULL CHECK (placements BETWEEN 0 AND 4),
  sha256 text CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  size_bytes bigint CHECK (size_bytes > 0),
  created_at timestamptz NOT NULL,
  placed_at timestamptz,
  ended_at timestamptz,
  checked_at timestamptz,
  ordinal bigint NOT NULL CHECK (ordinal > 0),
  disk_mib bigint CHECK (disk_mib > 0),
  started_at timestamptz,
  memory_mib bigint CHECK (memory_mib > 0),
  refused uuid[] NOT NULL DEFAULT '{}',
  refused_at timestamptz[] NOT NULL DEFAULT '{}',
  CHECK (cardinality(refused) = cardinality(refused_at) AND cardinality(refused) <= 4),
  CHECK (started_at IS NULL OR state <> 'waiting'),
  CHECK ((state IN ('published', 'failed', 'superseded')) = (ended_at IS NOT NULL)),
  CHECK (state NOT IN ('placed', 'started', 'built') OR (device_id IS NOT NULL AND executor_id IS NOT NULL
    AND placed_at IS NOT NULL)),
  CHECK (state NOT IN ('built', 'published') OR (sha256 IS NOT NULL AND size_bytes IS NOT NULL)),
  CHECK ((sha256 IS NULL) = (size_bytes IS NULL)),
  CHECK (size_bytes IS NULL OR size_bytes <= max_bytes)
);
CREATE INDEX vm_image_build_waiting ON hub.vm_image_build (checked_at NULLS FIRST, created_at, id)
  WHERE state = 'waiting';
CREATE INDEX vm_image_build_kind_waiting ON hub.vm_image_build (kind, id) WHERE state = 'waiting';
CREATE INDEX vm_image_build_live ON hub.vm_image_build (checked_at NULLS FIRST, id)
  WHERE state IN ('placed', 'started', 'built');
CREATE INDEX vm_image_build_device ON hub.vm_image_build (device_id) WHERE state IN ('placed', 'started', 'built');
CREATE INDEX vm_image_build_executor ON hub.vm_image_build (executor_id) WHERE state IN ('placed', 'started', 'built');
CREATE UNIQUE INDEX vm_image_build_commit ON hub.vm_image_build (kind, source_commit)
  WHERE state NOT IN ('failed', 'superseded');
CREATE INDEX vm_image_build_newest ON hub.vm_image_build (created_at DESC, id DESC);
CREATE UNIQUE INDEX vm_image_build_ordinal ON hub.vm_image_build (kind, ordinal DESC);
REVOKE ALL ON hub.vm_image_build FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.vm_image_build TO {writer};

CREATE TRIGGER vm_image_build_history AFTER UPDATE ON hub.vm_image_build
  FOR EACH ROW WHEN ((OLD.state IS DISTINCT FROM NEW.state) OR (OLD.reason IS DISTINCT FROM NEW.reason)
    OR (OLD.device_id IS DISTINCT FROM NEW.device_id) OR (OLD.executor_id IS DISTINCT FROM NEW.executor_id)
    OR (OLD.sha256 IS DISTINCT FROM NEW.sha256))
  EXECUTE FUNCTION hub.keep_row('hub', '', 'id', '', 'state,reason,device_id,executor_id,sha256', '');

CREATE TABLE hub.vm_image (
  sha256 text PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  kind text NOT NULL CHECK (kind IN ('golden', 'work')),
  size_bytes bigint NOT NULL CHECK (size_bytes > 0),
  build_id uuid NOT NULL UNIQUE REFERENCES hub.vm_image_build(id),
  source_commit text NOT NULL CHECK (source_commit ~ '^[0-9a-f]{40}$'),
  executor_id uuid NOT NULL,
  ordinal bigint NOT NULL CHECK (ordinal > 0),
  published_at timestamptz NOT NULL,
  retired_at timestamptz,
  CHECK (retired_at IS NULL OR retired_at >= published_at)
);
CREATE INDEX vm_image_current ON hub.vm_image (kind, ordinal DESC) WHERE retired_at IS NULL;
CREATE INDEX vm_image_retired ON hub.vm_image (retired_at DESC, sha256 DESC) WHERE retired_at IS NOT NULL;
CREATE INDEX vm_image_newest ON hub.vm_image (published_at DESC, sha256 DESC);
REVOKE ALL ON hub.vm_image FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.vm_image TO {writer};

CREATE TRIGGER vm_image_history AFTER UPDATE ON hub.vm_image
  FOR EACH ROW WHEN (OLD.retired_at IS DISTINCT FROM NEW.retired_at)
  EXECUTE FUNCTION hub.keep_row('hub', '', 'sha256', '', 'retired_at', '');

CREATE TABLE hub.vm_image_executor (
  executor_id uuid PRIMARY KEY,
  verified_at timestamptz NOT NULL
);
CREATE INDEX vm_image_executor_verified ON hub.vm_image_executor (verified_at DESC, executor_id);
REVOKE ALL ON hub.vm_image_executor FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.vm_image_executor TO {writer};

CREATE INDEX launcher_order_image_delete ON hub.launcher_order (device_id, (spec ->> 'image_sha256'), ended_at)
  WHERE kind = 'delete';
CREATE INDEX launcher_order_image_start ON hub.launcher_order (device_id, ((spec -> 'image') ->> 'sha256'), ended_at)
  WHERE kind = 'start';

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
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/image-builds/{id}/report', '/v1/platform/image-builds')
        )
      )
    ) IS TRUE
  ) NOT VALID;
