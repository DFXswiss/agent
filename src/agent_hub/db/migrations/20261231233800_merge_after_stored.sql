-- 20261231233800_merge_after_stored: by which level Review 2 follows the merge of a pull request, stored as its page shows it, and the merge requests that rest on it (ADR-1153)
-- requires: 20261230231200_merge_release
-- requires: 20261229174114_owner_head_live_requests
-- requires: 20261231083000_ci_creation
--
-- `hub.core_pull_merge_after`: agent.dfx.swiss shows only what lies in the hub's database as shown, worked out before the
-- page asks (KONZEPT E-101). Which level lets Review 2 follow the merge of a core pull request - an admin's release of
-- it, of its task, or the organization's setting - follows from the releases, the task links, the setting, the pull
-- request and the hub's switch, so the job `coordinator.next_steps` works it out for every open pull request every few
-- seconds, and a changed release for its own pull requests at once (`agent_hub.automerge.mergereleases.store`). The
-- route only reads the row.
-- - `level`: `pull`, `task` or `org`, null while the hub waits for both reviews.
-- - `releasable`: the pull request may take a release.
-- - `release`: the release that stands, `level`, `set_by` and `set_at`, of a task with `task_id` and `wg_id`; else null.
-- - `stored_at`: when the hub worked out this answer first.
-- One row per pull request, written when its answer changed. No history: every value is derived from tables that keep
-- their own. No decision reads it (`agent_hub.automerge.mergerules.FACT` is read live).
--
-- `hub.merge_request.review2_follows` marks a request whose last assessment passed because Review 2 follows the merge:
-- each look at it in GitHub's merge queue asks that again (`agent_hub.merging.executor._follow_gone`). A live request
-- GitHub's merge queue holds since before the column takes true where its pull request has no clean Review 2 of its
-- head: true only makes each look ask, and one that nothing lets go before Review 2 leaves the queue once and is assessed
-- again.
--
-- The check of `hub.audit_read_wait` also admits the audit rows `pr.merge_release` and `task.merge_release` and the
-- write log's rows of their two routes, which wait for the audit lock like those of the merge rules
-- (`agent_hub.audit.readwait.MERGE_RELEASE_ROUTES`). The rest is the check of 20261231083000_ci_creation; it stays
-- `NOT VALID` as before, so no stored row is read.
--
-- Additive: the previous hub code neither reads nor writes the table and the column, and every row it writes satisfies
-- the new check. No row is deleted (E-66).

CREATE TABLE hub.core_pull_merge_after (
  pull_id    uuid        PRIMARY KEY REFERENCES hub.core_pull (id),
  org_id     uuid        NOT NULL,
  level      text        CHECK (level IN ('pull', 'task', 'org')),
  releasable boolean     NOT NULL,
  release    jsonb,
  stored_at  timestamptz NOT NULL
);

REVOKE ALL ON hub.core_pull_merge_after FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_merge_after TO {writer};

ALTER TABLE hub.merge_request ADD COLUMN review2_follows boolean NOT NULL DEFAULT false;

UPDATE hub.merge_request m SET review2_follows = true
WHERE m.state IN ('queued', 'running') AND m.enqueued_at IS NOT NULL
  AND EXISTS (
    SELECT 1 FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number
    WHERE r.org_id = m.org_id AND r.full_name = m.repo
      AND NOT (p.review2_on_head AND p.review2_result IS NOT DISTINCT FROM 'no_defect')
  );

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
        OR (
          detail->>'method' = 'POST'
          AND detail->>'route' = '/v1/device/github-mirror/{{owner}}/{{name}}/ci-reports'
        )
      )
    ) IS TRUE
  ) NOT VALID;
