-- 20261229000500_org_release_branches: The release branches of an organization, a setting in place of a constant (ADR-3800, amendment of 2026-12-29)
-- requires: 20261228161500_org_merge_owner
--
-- `hub.org_release_branches` names the branches of an organization whose workflow runs a session never re-runs outside
-- the pull requests of its own task, in lower case: the hub's check H4d reads it with every registration. An
-- organization without a row has every branch as a release branch (fail closed). `set_by` is null for the row of this
-- migration and for the one a new organization starts with.
--
-- The default of `branches` is the initial value of every organization, now and later: exactly the three names that
-- stood in the code of the hub until now. An admin's change overwrites the row, and the trigger keeps the old one in
-- `hub.row_history` (rule E-66). The hub deletes no row.
--
-- The check of `hub.audit_read_wait` also admits the setting's audit row and the write log's rows of its route, which
-- wait for the audit lock like those of the merge rules (`agent_hub.audit.readwait`). The rest is the check of
-- 20261228161500_org_merge_owner; it stays `NOT VALID` as before, so no stored row is read.
--
-- Additive: the previous hub code neither reads nor writes the table and keeps its constant.

CREATE TABLE hub.org_release_branches (
  org_id   uuid        PRIMARY KEY,
  branches text[]      NOT NULL DEFAULT ARRAY['main', 'master', 'staging']
    CHECK (cardinality(branches) <= 10 AND COALESCE(array_ndims(branches), 1) = 1
      AND array_position(branches, NULL) IS NULL AND branches::text = lower(branches::text)),
  set_by   uuid,
  set_at   timestamptz NOT NULL
);

CREATE TRIGGER org_release_branches_history AFTER UPDATE OR DELETE ON hub.org_release_branches
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '');

INSERT INTO hub.org_release_branches (org_id, set_at) SELECT id, now() FROM hub.org;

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
      )
    ) IS TRUE
  ) NOT VALID;

REVOKE ALL ON hub.org_release_branches FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.org_release_branches TO {writer};
