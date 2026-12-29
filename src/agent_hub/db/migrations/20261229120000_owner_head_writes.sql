-- 20261229120000_owner_head_writes: the heads the platform's writes published, and the merge requests that used a merge owner's exemption (ADR-695, addendum of 2026-12-29)
-- requires: 20261228161500_org_merge_owner
--
-- `hub.core_head_write` keeps, per succeeded `github.push`, `github.rebase` or `github.create_branch` of a session, the
-- head it published in a listed core repository (`agent_hub.automerge.heads`): the repository, the branch, the head,
-- the head the branch was at before (`before_sha`; `created` for a write that created the branch; for the record
-- only) and, of a push, the head's boundary commits (`boundaries`: the commits reachable from the head over all
-- parents, not in the repository's default branch and not made by the task, that the head reaches through the task's
-- own commits alone; null when the device could not name them), as the device named them with the operation's
-- `succeeded` transition. A row is never changed or deleted.
--
-- `hub.core_head_chain` proves the content of a head: it answers the task of the newest row with boundaries of the
-- head and, recursively, of each of its boundaries (the newest walk knows the most commits of the task, so the task's
-- next push heals a lost report), or null when the proof breaks: a head or boundary no row with boundaries names, a
-- head that rests on itself or on a head its own proof already rests on (a cycle; two heads that rest on the same
-- proven head are none), or more than 200 heads in the proof, a head reached on two ways counted twice. The branch (`ref`) plays no part: a head's content is the same on every branch. A merge owner's
-- exemption (`agent_hub.automerge.owners.HEAD_OWN`) holds only while every task it answers is a task of such a person
-- and no task of anybody else wrote to the branch since the pull request was opened: every commit the branch carries
-- besides the default branch is then the owner's tasks' own work, whatever the branch's heads were in between. A
-- function of its own, so its one query is planned once per connection (PL/pgSQL keeps the plan).
--
-- `hub.merge_request.owner_exempt` marks a request whose last assessment lifted a merge owner's exemption: the
-- executor checks that person's authority again right before the write and at every look at it in GitHub's merge queue
-- (`agent_hub.merging.executor`).
--
-- Additive: the previous hub code neither reads nor writes the table, the function or the column, whose default is
-- false. No row comes from before: no record of the hub names the head of a write before this migration (parameters
-- and results of operations are sealed, involvement rows name no head), so a pull request open at the rollout keeps
-- everybody's rules until the next push of the owner's task, whose boundaries pass over the task's own commits.

CREATE TABLE hub.core_head_write (
  operation_id  uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  task_id       uuid        NOT NULL,
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  branch        text        NOT NULL CHECK (octet_length(branch) BETWEEN 1 AND 255),
  head_sha      text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  before_sha    text        CHECK (before_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  created       boolean     NOT NULL DEFAULT false,
  boundaries    text[]      CHECK (cardinality(boundaries) <= 4),
  at            timestamptz NOT NULL,
  CHECK (NOT created OR before_sha IS NULL)
);

CREATE INDEX core_head_write_branch ON hub.core_head_write (repo_id, branch, at) INCLUDE (task_id);
CREATE INDEX core_head_write_head ON hub.core_head_write (repo_id, head_sha) INCLUDE (task_id, boundaries);

ALTER TABLE hub.merge_request ADD COLUMN owner_exempt boolean NOT NULL DEFAULT false;

REVOKE ALL ON hub.core_head_write FROM PUBLIC;
GRANT SELECT, INSERT ON hub.core_head_write TO {writer};

CREATE FUNCTION hub.core_head_chain(repo uuid, ref text, head text) RETURNS uuid[]
  LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  RETURN (
    WITH RECURSIVE proof (sha) AS (
      SELECT head
      UNION ALL
      SELECT b.sha FROM proof CROSS JOIN LATERAL (
        SELECT x.boundaries FROM hub.core_head_write x
        WHERE x.repo_id = repo AND x.head_sha = proof.sha AND x.boundaries IS NOT NULL
        ORDER BY x.at DESC, x.operation_id DESC LIMIT 1
      ) n CROSS JOIN LATERAL unnest(n.boundaries) AS b (sha)
    ) CYCLE sha SET looped USING way, bounded AS MATERIALIZED (
      SELECT sha, looped FROM proof LIMIT 201
    ), w AS (
      SELECT DISTINCT ON (x.head_sha) x.task_id, x.head_sha FROM hub.core_head_write x
      WHERE x.repo_id = repo AND x.head_sha IN (SELECT sha FROM bounded) AND x.boundaries IS NOT NULL
      ORDER BY x.head_sha, x.at DESC, x.operation_id DESC
    )
    SELECT CASE WHEN (SELECT count(*) FROM bounded) <= 200
      AND NOT EXISTS (SELECT 1 FROM bounded WHERE looped)
      AND NOT EXISTS (SELECT 1 FROM bounded WHERE NOT EXISTS (SELECT 1 FROM w WHERE w.head_sha = bounded.sha))
      THEN (SELECT array_agg(DISTINCT w.task_id) FROM w) END
  );
END
$$;
REVOKE ALL ON FUNCTION hub.core_head_chain(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_head_chain(uuid, text, text) TO {writer};
