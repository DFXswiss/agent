-- 20261226103900_audit_wait_work_start: the write log rows of the work start and of a placed test run's report and cancel wait for their place in the audit chain
-- requires: 20261225105448_release_update
--
-- ADR-1191 V23 and V66, the owner's rule that every request answers within 100 ms: `POST /v1/device/work-start`,
-- `POST /v1/device/run-placements/report` and `POST /v1/device/run-placements/cancel` are audited by the request
-- pipeline's generic row (`agent_hub.audit.generic_routes`). Their first write log row of a key (`request.write`, or
-- `request.refused` of a refused request) waited for the global audit lock before the answer left. It takes the way of
-- 20261221090500_audit_wait_writes (`agent_hub.audit.readwait.deferrable_write`): while another transaction holds the
-- lock it is stored in `hub.audit_read_wait`, and a pass of the read log's sweeper appends it later. These routes write
-- no row of their own (their records are `hub.work_start` and `hub.run_placement`), so only the write log clause widens:
-- exactly the method `POST` with one of these three route templates.
-- The check replaces the one of 20261225105448_release_update, the newest before it, and keeps everything that one
-- admits (`tests/platform/hub/audit/test_readwait_routes.py` compares every version of the check with the one before
-- it). The clause is required to be TRUE (`IS TRUE`), as there.
-- Additive: the check only widens, added NOT VALID like before; a previous hub neither writes nor appends such a row, so
-- after a rollback such a row waits for a release that knows it.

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
        OR (
          detail->>'method' = 'PUT'
          AND detail->>'route' IN (
            '/v1/device/contexts/{object}/chunks/{index}',
            '/v1/workgroups/{wg}/attachments/{object}/chunks/{index}'
          )
        )
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/device/release-update/report')
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/device/work-start',
            '/v1/device/run-placements/report',
            '/v1/device/run-placements/cancel'
          )
        )
      )
    ) IS TRUE
  ) NOT VALID;
