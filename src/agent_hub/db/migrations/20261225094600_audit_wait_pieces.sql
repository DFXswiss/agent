-- 20261225094600_audit_wait_pieces: the write log rows of the two routes that take one sealed piece of an object wait for their place in the audit chain
-- requires: 20261223114500_vm_images
--
-- ADR-1191, the owner's rule that every request answers within 100 ms: `PUT /v1/device/contexts/{object}/chunks/{index}`
-- (a piece of a session's checkpoint) and `PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}` (a piece of a
-- file attached to a prompt) are audited by the request pipeline's generic row (`agent_hub.audit.generic_routes`). Their
-- first write log row of a key (`request.write`, or `request.refused` of a refused request) takes the way of
-- 20261221090500_audit_wait_writes (`agent_hub.audit.readwait.PIECE_ROUTES`): while another transaction holds the global
-- audit lock it is stored in `hub.audit_read_wait` instead of waiting for the lock, and a pass of the read log's sweeper
-- appends it later. The rows of the commits of these objects are written as before.
-- The check replaces the one of 20261223114500_vm_images and admits exactly what that one admits plus these two routes,
-- with the method `PUT` only.
-- Additive: the check only widens, added NOT VALID like before; a previous hub neither writes nor reads such a row, so
-- after a rollback such a row waits for a release that knows it.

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
        OR (
          detail->>'method' = 'PUT'
          AND detail->>'route' IN (
            '/v1/device/contexts/{object}/chunks/{index}',
            '/v1/workgroups/{wg}/attachments/{object}/chunks/{index}'
          )
        )
      )
    ) IS TRUE
  ) NOT VALID;
