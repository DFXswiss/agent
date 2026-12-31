-- 20261231233800_merge_after_stored: by which level Review 2 follows the merge of a pull request, stored as its page shows it, and the merge requests that rest on it (ADR-1153)
-- requires: 20261230231200_merge_release
-- requires: 20261229174114_owner_head_live_requests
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
-- Additive: the previous hub code neither reads nor writes the table and the column. No row is deleted (E-66).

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
