-- 20261227044500_audit_wait_installation: the audit rows of an organization's choice of its App's installation wait for their place in the audit chain
-- requires: 20261226234000_org_unique_name
--
-- ADR-1191 V52: `PUT /v1/github-identities/{id}/installation` waited for the global audit lock as long as another
-- transaction held it, beyond the 100 ms of every request (E-87). Its row `github.installation` and the first write log
-- row of a key of the route take the way of 20261221113000_audit_wait_head_read, the sibling route of the same record:
-- while the lock is held they are stored in `hub.audit_read_wait`, committed with the change, instead of waiting. The
-- check keeps everything the one of 20261226234000_org_unique_name admits and adds exactly this action and this route
-- with the method `PUT`. Additive: the check only widens, added NOT VALID like before, so no stored row is read; a
-- previous hub neither writes nor reads such a row, so after a rollback such a row waits for a release that knows it.

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN (
      'audit.repeat',
      'org.pull_overview',
      'org.unique_name',
      'github.installation',
      'github.head_read_installation',
      'device.launcher_order',
      'pr.release_approval'
    )
    OR (
      action IN ('request.write', 'request.refused')
      AND (
        (
          detail->>'method' = 'PUT'
          AND detail->>'route' IN (
            '/v1/orgs/{org}/pull-overview',
            '/v1/orgs/{org}/unique-name',
            '/v1/github-identities/{id}/installation',
            '/v1/github-identities/{id}/head-read-installation'
          )
        )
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
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/measuring-jobs/{id}/start', '/v1/device/measuring-jobs/{id}/end')
        )
      )
    ) IS TRUE
  ) NOT VALID;
