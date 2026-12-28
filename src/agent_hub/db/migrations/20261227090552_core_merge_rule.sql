-- 20261227090552_core_merge_rule: When the hub merges a pull request, a setting per repository and base in place of a constant (ADR-1153, amendment of 2026-12-26)
-- requires: 20261227081000_audit_wait_loki
-- requires: 20261217195912_pull_overview
--
-- `hub.core_merge_rule` is an organization's setting of when the hub merges a finished pull request of a repository
-- (`owner/name` in lower case) into a base: `review1` - after a clean Review 1, Review 2 follows the merge - or `both` -
-- after both reviews, the stored form of the default. Without a row both reviews hold, as before. `pulls` says for whose
-- pull requests `review1` holds: `all`, or `admins`, those of a task whose owner is an admin of the organization. An
-- admin's change overwrites the row, and the trigger keeps the old one in `hub.row_history` (rule E-66). The hub deletes
-- no row. The bases `staging` and `main` are refused here and by the route. `set_by` is null for the rows of this
-- migration.
--
-- The rows below carry the rule over that stood in the code of the hub until now (dfxswiss/agent, develop), and the
-- value the owner ordered with this setting (dfxswiss/app, develop: the pull requests of admins only), each for the
-- organization that lists the repository as a coordinated one.
--
-- The check of `hub.audit_read_wait` also admits the setting's audit row and the write log's rows of its route, which
-- wait for the audit lock like those of the overview setting (`agent_hub.audit.readwait`). NOT VALID: the rows stored
-- before satisfy the older, narrower check.

CREATE TABLE hub.core_merge_rule (
  org_id      uuid        NOT NULL,
  repo        text        NOT NULL CHECK (repo = lower(repo) AND length(repo) BETWEEN 3 AND 201),
  base        text        NOT NULL CHECK (length(base) BETWEEN 1 AND 255 AND lower(base) NOT IN ('staging', 'main')),
  merge_after text        NOT NULL CHECK (merge_after IN ('review1', 'both')),
  pulls       text        NOT NULL CHECK (pulls IN ('all', 'admins')),
  set_by      uuid,
  set_at      timestamptz NOT NULL,
  PRIMARY KEY (org_id, repo, base),
  CHECK (merge_after = 'review1' OR pulls = 'all')
);

CREATE TRIGGER core_merge_rule_history AFTER UPDATE OR DELETE ON hub.core_merge_rule
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id,repo,base', '', '', '');

INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_by, set_at)
SELECT r.org_id, lower(r.full_name), 'develop', 'review1',
  CASE lower(r.full_name) WHEN 'dfxswiss/agent' THEN 'all' ELSE 'admins' END, NULL, now()
FROM hub.core_repo r
WHERE lower(r.full_name) IN ('dfxswiss/agent', 'dfxswiss/app') AND r.unlisted_at IS NULL AND r.coordinated
ON CONFLICT (org_id, repo, base) DO NOTHING;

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
            '/v1/orgs/{{org}}/pull-overview',
            '/v1/orgs/{{org}}/unique-name',
            '/v1/orgs/{{org}}/merge-rules',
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
      )
    ) IS TRUE
  ) NOT VALID;

REVOKE ALL ON hub.core_merge_rule FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_merge_rule TO {writer};
