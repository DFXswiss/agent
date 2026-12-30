-- 20261230061049_audit_wait_list_search: a search of a list never waits for the audit lock (LISTS-VIEWS)
-- requires: 20261229040300_audit_wait_pr_involvement
--
-- `POST /v1/workgroups/{{wg}}/logs/search`, `POST /v1/me/step-confirmations/search` and
-- `POST /v1/platform/invites/search` are the pages of their lists for a search text, which travels in the body and not
-- in the address (`agent_hub.events.views`). They write nothing, so their audit is the write log's row `request.write`
-- (ADR-063 section 1), and an append of that row would wait while another transaction holds the global audit lock. The
-- check of `hub.audit_read_wait` admits the rows of these routes too (`agent_hub.audit.readwait.SEARCH_ROUTES`), so
-- they wait for their place instead. The rest is the check of 20261229040300_audit_wait_pr_involvement; it stays
-- `NOT VALID` as before, so no stored row is read.
--
-- Additive: the previous hub code has no such route and stores no such row.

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
        OR (detail->>'method' = 'POST' AND detail->>'route' = '/v1/me/pr-involvement')
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' IN (
            '/v1/workgroups/{{wg}}/logs/search',
            '/v1/me/step-confirmations/search',
            '/v1/platform/invites/search'
          )
        )
      )
    ) IS TRUE
  ) NOT VALID;
