-- 20261230180001_merge_release: an admin releases one pull request or one task to merge after Review 1 (ADR-1153)
-- requires: 20261228161500_org_merge_owner
-- requires: 20261230061049_audit_wait_list_search
--
-- `hub.core_pull_merge_release` releases one core pull request, `hub.task_merge_release` one task with every pull request
-- of it: while `released`, the hub merges after a clean Review 1 of the head and Review 2 follows the merge, as the rule
-- `review1` of `hub.core_merge_rule` says it for a repository and base (`agent_hub.automerge.mergereleases`). Without a
-- row, and with `released` false, the next level decides. An admin's change overwrites the row, `set_by` and `set_at`
-- name it, and the trigger keeps the old one in `hub.row_history` (rule E-66). The hub deletes no row.
--
-- The check of `hub.audit_read_wait` also admits the two audit rows and the write log's rows of their routes, which wait
-- for the audit lock like those of the merge rules (`agent_hub.audit.readwait`). NOT VALID: the rows stored before
-- satisfy the older, narrower check. The rest is the check of 20261230061049_audit_wait_list_search.
--
-- Additive: the previous hub code neither reads nor writes the tables, and every row it writes satisfies the new check.

CREATE TABLE hub.core_pull_merge_release (
  repo_id   uuid        NOT NULL,
  number    integer     NOT NULL CHECK (number > 0),
  org_id    uuid        NOT NULL,
  released  boolean     NOT NULL,
  set_by    uuid        NOT NULL,
  set_at    timestamptz NOT NULL,
  PRIMARY KEY (repo_id, number)
);

CREATE TRIGGER core_pull_merge_release_history AFTER UPDATE OR DELETE ON hub.core_pull_merge_release
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '');

CREATE TABLE hub.task_merge_release (
  task_id   uuid        PRIMARY KEY,
  org_id    uuid        NOT NULL,
  released  boolean     NOT NULL,
  set_by    uuid        NOT NULL,
  set_at    timestamptz NOT NULL
);

CREATE TRIGGER task_merge_release_history AFTER UPDATE OR DELETE ON hub.task_merge_release
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'task_id', '', '', '');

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

REVOKE ALL ON hub.core_pull_merge_release, hub.task_merge_release FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_merge_release, hub.task_merge_release TO {writer};
