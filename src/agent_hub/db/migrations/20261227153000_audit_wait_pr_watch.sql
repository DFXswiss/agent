-- 20261227153000_audit_wait_pr_watch: the write log rows of a report of the pull request watch wait for their place
-- requires: 20261227090552_core_merge_rule
--
-- A device reports the state of its pull requests with `POST /v1/device/pr-watch`. A report that audits nothing leaves
-- the write log's row `request.write`, the first one of a window. While another transaction held the global audit lock,
-- the answer waited for that lock and for a commit of the row alone, beyond the 100 ms of every request (ADR-1191 V17).
-- The check of the waiting rows now also admits the write log's rows of this route
-- (`agent_hub.audit.readwait.PR_WATCH_ROUTE`), so such a row waits for its place instead. The rest is the check of
-- 20261227090552_core_merge_rule; it stays `NOT VALID` as before, so no stored row is read.

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN (
      'audit.repeat',
      'org.pull_overview',
      'org.unique_name',
      'org.merge_rule',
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
            '/v1/orgs/{org}/merge-rules',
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
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/device/loki/query')
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/device/pr-watch')
      )
    ) IS TRUE
  ) NOT VALID;
