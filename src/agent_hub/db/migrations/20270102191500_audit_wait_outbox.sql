-- 20270102191500_audit_wait_outbox: the answer to an outbox push never waits for the audit lock (ADR-048)
-- requires: 20270102113500_audit_wait_sign_in_places
--
-- `POST /v1/device/outbox` answers a push that waits for its turn at once, and `POST /v1/device/outbox/answer` hands out
-- the answer later (`agent_hub.outbox.later`). The audit of a push without a row of its own, and of the question for its
-- answer, is the write log's row `request.write` (ADR-063 section 1), and an append of that row would wait while another
-- transaction holds the global audit lock. The check of `hub.audit_read_wait` admits the rows of both routes too
-- (`agent_hub.audit.readwait.OUTBOX_ROUTES`), so they wait for their place instead. The rest is the check of
-- 20270102113500_audit_wait_sign_in_places; it stays `NOT VALID` as before, so no stored row is read.
--
-- Additive: the previous hub code stores no such row, and one a newer hub left is skipped and kept by it
-- (`agent_hub.audit.readwait._accepted`).

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN (
      'audit.repeat',
      'org.pull_overview',
      'org.unique_name',
      'org.merge_rule',
      'org.merge_owner',
      'org.release_branches',
      'pr.merge_release',
      'task.merge_release',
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
            '/v1/orgs/{{org}}/pull-overview',
            '/v1/orgs/{{org}}/unique-name',
            '/v1/orgs/{{org}}/merge-rules',
            '/v1/orgs/{{org}}/merge-owners',
            '/v1/orgs/{{org}}/release-branches',
            '/v1/orgs/{{org}}/pulls/{{owner}}/{{name}}/{{number}}/merge-release',
            '/v1/tasks/{{task}}/merge-release',
            '/v1/github-identities/{{id}}/installation',
            '/v1/github-identities/{{id}}/head-read-installation'
          )
        )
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
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/device/loki/query')
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/device/pr-watch')
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/device/sign-in-places')
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/me/pr-involvement')
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/workgroups/{{wg}}/logs/search',
            '/v1/me/step-confirmations/search',
            '/v1/platform/invites/search',
            '/v1/platform/operations/search'
          )
        )
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' = '/v1/device/github-mirror/{{owner}}/{{name}}/ci-reports'
        )
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN ('/v1/device/outbox', '/v1/device/outbox/answer')
        )
      )
    ) IS TRUE
  ) NOT VALID;
