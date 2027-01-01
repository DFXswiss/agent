-- 20261231083000_ci_creation: The check run creations of a device's CI controller without an answer, and what the hub authorized (ADR-4550)
-- requires: 20261230184500_hub_ci_report
-- requires: 20261230061049_audit_wait_list_search
--
-- `hub.ci_creation`: one row per creation of a check run whose answer never reached the CI controller of a device, from
-- the controller's first question about it (`POST /v1/device/github-mirror/{{owner}}/{{name}}/ci-reports`,
-- `agent_hub.ghmirror.cireports`). `id` is the controller's own, given before it sent the creation. `attempts` is how
-- often the controller sent it, `attempted_at` when the hub first heard of the newest of them, `sent` what that one said
-- (NULL where no controller named it, as after an older file was put back), `granted` how often it may send it, `reason` why the last of these was granted (`absent`: the record proved that no check run exists;
-- `unproven`: it did not) and `unproven` the reports a creation without a proof was granted for, each once; the last one
-- while it is not spent goes over to the report the controller has to say by then. So the hub
-- alone decides on a second creation (KONZEPT E-76), and an authorization outlasts a restart of either side. `org_id` is
-- the organization for which the device served the repository; only a device that serves it for the same one takes the
-- creation over, and the row then names that device.
--
-- The hub does not delete (E-66): the writer holds no DELETE and an overwritten row is kept by `hub.keep_row()`.
--
-- The check of `hub.audit_read_wait` admits the write log's row of the route (`agent_hub.audit.readwait
-- .CI_REPORTS_ROUTE`), so no request of it waits for the audit lock. The rest is the check of
-- 20261230061049_audit_wait_list_search; it stays `NOT VALID` as before, so no stored row is read.
--
-- Additive: the previous hub code has no such route, never names the table and stores no such waiting row.

CREATE TABLE hub.ci_creation (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  device_id     uuid        NOT NULL REFERENCES hub.device (id),
  repo          text        NOT NULL CHECK (length(repo) <= 140),
  head_sha      text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  name          text        NOT NULL CHECK (name ~ '^agent/[a-z0-9][a-z0-9_-]{{0,39}}$'),
  sent_at       timestamptz NOT NULL,
  attempts      integer     NOT NULL CHECK (attempts > 0),
  attempted_at  timestamptz NOT NULL,
  sent          text        CHECK (sent IN ('queued', 'in_progress', 'success', 'failure', 'cancelled', 'neutral')),
  granted       integer     NOT NULL,
  reason        text        CHECK (reason IN ('absent', 'unproven')),
  unproven      text[]      NOT NULL DEFAULT ARRAY[]::text[]
    CHECK (unproven <@ ARRAY['queued', 'in_progress', 'success', 'failure', 'cancelled', 'neutral']),
  CHECK (granted >= attempts),
  CHECK (granted = 1 OR attempts > 1 OR reason IS NOT NULL)
);

CREATE TRIGGER ci_creation_history AFTER UPDATE OR DELETE ON hub.ci_creation
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'id', '', '', '');

REVOKE ALL ON hub.ci_creation FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.ci_creation TO {writer};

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
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' = '/v1/device/github-mirror/{{owner}}/{{name}}/ci-reports'
        )
      )
    ) IS TRUE
  ) NOT VALID;
