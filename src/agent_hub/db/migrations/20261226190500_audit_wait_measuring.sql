-- 20261226190500_audit_wait_measuring: the write log rows of the VMs of a measuring run wait for their place in the audit chain
-- requires: 20261226103900_audit_wait_work_start
-- requires: 20261226190000_measuring_placements
--
-- ADR-2852, ADR-1191: a runner device starts and ends the VMs of a measuring run with two routes, which are audited by
-- the request pipeline's generic row (`agent_hub.audit.generic_routes`). Their first write log row of a key takes the
-- way of 20261221090500_audit_wait_writes: while another transaction holds the global audit lock it is stored in
-- `hub.audit_read_wait` instead of waiting for the lock. The check keeps everything the one of
-- 20261226103900_audit_wait_work_start admits and adds exactly the method `POST` with one of the two route templates.
-- Additive: the check only widens, added NOT VALID like before; a previous hub neither writes nor reads such a row, so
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
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/device/work-start',
            '/v1/device/run-placements/report',
            '/v1/device/run-placements/cancel'
          )
        )
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/measuring-jobs/{{id}}/start', '/v1/device/measuring-jobs/{{id}}/end')
        )
      )
    ) IS TRUE
  ) NOT VALID;
