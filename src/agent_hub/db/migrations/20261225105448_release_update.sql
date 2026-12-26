-- 20261225105448_release_update: the update of a runner device in a production rollout (ADR-1821 section 14)
-- requires: 20261224114757_release_canary
-- requires: 20261225094600_audit_wait_pieces
--
-- `release_update` is the one update of one runner device for one release request (`agent_hub.release.update`):
-- `agent-hub release update` orders it (`ordered`), the device's own update service fetches it, checks the approval and
-- the commit by itself and reports `started`, then `done` or `failed` with its reason and the exit code of
-- `runner_update.py`. `runner_sha` is the release commit the device names for its runner after a done update: its report
-- alone, which proves nothing (the hub goes by `hub.device.runner_commit`). An update that ended is never ordered again.
--
-- The rows `pr.release_approval` of these updates and the write log's first row of `POST
-- /v1/device/release-update/report` never wait for the global audit lock (ADR-1191): appended at once while the lock is
-- free, else stored in `hub.audit_read_wait` to wait for their place (`readwait.TARGETED`, `readwait.RELEASE_ROUTE`).
-- The check of that table admits them here: exactly the check of 20261225094600_audit_wait_pieces plus these two, added
-- NOT VALID like the earlier widenings (it only widens).
--
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the table and writes no
-- waiting row of these kinds.

CREATE TABLE hub.release_update (
  release_id  uuid        NOT NULL REFERENCES hub.release_request (id),
  device_id   uuid        NOT NULL,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  commit_sha  text        NOT NULL CHECK (commit_sha ~ '^[0-9a-f]{{40}}$'),
  state       text        NOT NULL CHECK (state IN ('ordered', 'started', 'done', 'failed')),
  reason      text        CHECK (reason ~ '^[a-z0-9_]{{1,64}}$'),
  exit_status integer     CHECK (exit_status BETWEEN 0 AND 255),
  runner_sha  text        CHECK (runner_sha ~ '^[0-9a-f]{{40}}$'),
  ordered_at  timestamptz NOT NULL,
  updated_at  timestamptz NOT NULL,
  PRIMARY KEY (release_id, device_id),
  CHECK ((state = 'failed') = (reason IS NOT NULL)),
  CHECK (runner_sha IS NULL OR state = 'done')
);
-- the open update of a device, asked for by every platform device once a minute (`agent_hub.release.update.order`)
CREATE INDEX release_update_open ON hub.release_update (device_id) WHERE state IN ('ordered', 'started');

CREATE TRIGGER release_update_history AFTER UPDATE OR DELETE ON hub.release_update
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'release_id,device_id', '', '', '');

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN ('audit.repeat', 'org.pull_overview', 'github.head_read_installation', 'device.launcher_order',
      'pr.release_approval')
    OR (
      action IN ('request.write', 'request.refused')
      AND (
        (detail->>'method' = 'PUT'
          AND detail->>'route' IN ('/v1/orgs/{{org}}/pull-overview', '/v1/github-identities/{{id}}/head-read-installation'))
        OR (detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/launcher/orders/{{id}}/result', '/v1/device/launcher/report'))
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
          AND detail->>'route' IN ('/v1/device/image-builds/{{id}}/report', '/v1/platform/image-builds')
        )
        OR (
          detail->>'method' = 'PUT'
          AND detail->>'route' IN (
            '/v1/device/contexts/{{object}}/chunks/{{index}}',
            '/v1/workgroups/{{wg}}/attachments/{{object}}/chunks/{{index}}'
          )
        )
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/device/release-update/report')
      )
    ) IS TRUE
  ) NOT VALID;

REVOKE ALL ON hub.release_update FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.release_update TO {writer};
