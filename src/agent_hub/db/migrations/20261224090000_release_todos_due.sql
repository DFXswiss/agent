-- 20261224090000_release_todos_due: the queue of the count of open to-dos of the tasks a release pull request contains (docs/platform/pull-request-records.md, "Releases")
-- requires: 20261214173809_core_pull_stages
-- requires: 20261223134000_pull_records
--
-- `hub.core_pull.contained_open_todos` of an open release pull request is the count of the open to-dos of the tasks it
-- contains, information only: nothing reads it for a merge or a release. A release pull request R (`release`, `state`
-- `open`) of a repository contains the merged pull requests P of that repository whose stage row
-- (`hub.core_pull_stage`, kept by the job `glance.stages`) for R's base is `outstanding` and that are on R's head: P was
-- merged into R's head (`P.base = R.head`), or P's stage row for R's head is `reached`. The tasks it contains are the
-- tasks linked to those P (`hub.core_pull_task`, distinct), and the count is the sum of their kept `hub.task.open_todos`
-- (0 without one). A release pull request that is no longer open keeps its last count; nothing resets it.
--
-- Nothing counts in a request (the page reads the kept column). While the switch `task_todos` is on, the transaction
-- that changes what the count depends on queues its repository here, after its last write of a task, a pull request or
-- a link (lock order: the task's row, then the pull request's row, then this row): a change of a task's count of open
-- to-dos (`agent_hub.records.store`), a stage row that is new or whose state changed (`agent_hub.glance.check.write`), a
-- new task link of a merged pull request (a device's involvement row, a title), and a release pull request that is new
-- or whose state, base or head changed (the writers of `hub.core_pull`). The job `records.contained` counts every open
-- release pull request of a queued repository in one statement and marks the row counted. Off, nothing writes or reads
-- this table.
--
-- - `release_todos_due`: one row per repository, overwritten by every request (`requested_at` the newest, `counted_at`
--   NULL); open while `counted_at` is NULL. The job marks it counted only when no newer request came during its count
--   (`requested_at` as read), so such a request stays open. Never deleted; no grant holds DELETE.
-- - `release_todos_due_open`: the open rows by the time of their request, the job's due list.
-- - `core_pull_stage_outstanding`: the outstanding stages of a repository's branch, the contents of a release.
-- - `core_pull_open_release`: the open release pull requests of a repository, the rows the count writes.

CREATE TABLE hub.release_todos_due (
  repo_id       uuid        PRIMARY KEY REFERENCES hub.core_repo (id),
  org_id        uuid        NOT NULL,
  requested_at  timestamptz NOT NULL,
  counted_at    timestamptz
);

CREATE INDEX release_todos_due_open ON hub.release_todos_due (requested_at) WHERE counted_at IS NULL;
CREATE INDEX core_pull_stage_outstanding ON hub.core_pull_stage (repo_id, branch, number) WHERE state = 'outstanding';
CREATE INDEX core_pull_open_release ON hub.core_pull (repo_id, number) WHERE release AND state = 'open';

REVOKE ALL ON hub.release_todos_due FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.release_todos_due TO {writer};
