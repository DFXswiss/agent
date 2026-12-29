-- 20261228161500_org_merge_owner: the persons whose finished pull requests the hub merges at once, a setting of the organization (ADR-695, addendum of 2026-12-28)
-- requires: 20261228123000_person_acts
-- requires: 20261227153000_audit_wait_pr_watch
-- requires: 20261224121328_pull_record_pull_merge
--
-- `hub.org_merge_owner` names the persons of an organization whose finished pull requests the hub merges with no hold
-- beyond the conditions of every merge (`agent_hub.automerge.owners`): the holds `not_admin`, `not_eligible` and
-- `protected_path` fall away for them. A row counts only while it is not ended and the person is an admin of the
-- organization (`hub.org_member`) at the statement that decides. An admin's change overwrites the row - an end sets
-- `ended_at`, a new start clears it - and the trigger keeps the old one in `hub.row_history` (rule E-66). The hub
-- deletes no row. `set_by` is null for the rows of this migration.
--
-- The rows below carry the owner's decision of 2026-12-28 over: for each organization that is not private, the person
-- who created it, while that person is an active admin of it. No person is named here.
--
-- `hub.merge_request.origin` also admits `owner`, the hub's merge of such a person's pull request that no task links
-- (`agent_hub.automerge.unlinked`), ordered in the organization's default workgroup. A head gets a new request only
-- after a refusal whose reason passes, at most three per head, each with the key of its attempt
-- (`merge_request_key_hub`); the index `merge_request_owner_head` finds the requests of a head. No row of that origin
-- exists yet, and the table is locked by the change of its check above, so the index is built in this transaction.
--
-- The check of `hub.audit_read_wait` also admits the setting's audit row and the write log's rows of its route, which
-- wait for the audit lock like those of the merge rules (`agent_hub.audit.readwait`). NOT VALID: the rows stored before
-- satisfy the older, narrower check. The rest is the check of 20261227153000_audit_wait_pr_watch.
--
-- Additive: the previous hub code neither reads nor writes the table, and every row it writes satisfies the new checks.

CREATE TABLE hub.org_merge_owner (
  org_id     uuid        NOT NULL,
  person_id  uuid        NOT NULL,
  set_by     uuid,
  set_at     timestamptz NOT NULL,
  ended_at   timestamptz,
  PRIMARY KEY (org_id, person_id),
  CHECK (ended_at IS NULL OR ended_at = set_at)
);

CREATE TRIGGER org_merge_owner_history AFTER UPDATE OR DELETE ON hub.org_merge_owner
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id,person_id', '', '', '');

INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at)
SELECT o.id, o.created_by, NULL, now()
FROM hub.org o JOIN hub.org_member m ON m.org_id = o.id AND m.principal_id = o.created_by
WHERE NOT o.private AND m.kind = 'user' AND m.role = 'admin' AND m.removed_seq IS NULL
ON CONFLICT (org_id, person_id) DO NOTHING;

ALTER TABLE hub.merge_request DROP CONSTRAINT merge_request_origin_check;
ALTER TABLE hub.merge_request ADD CONSTRAINT merge_request_origin_check
  CHECK (origin IN ('api', 'auto_merge', 'merge_order', 'coordinator', 'release', 'records_outside', 'owner'));
CREATE INDEX merge_request_owner_head ON hub.merge_request (org_id, repo, number, head_sha)
  WHERE origin = 'owner';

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

REVOKE ALL ON hub.org_merge_owner FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.org_merge_owner TO {writer};
