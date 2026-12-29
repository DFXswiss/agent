-- 20261229120000_owner_head_writes: the heads the platform's writes published, and the merge requests that used a merge owner's exemption (ADR-695, addendum of 2026-12-29)
-- requires: 20261228161500_org_merge_owner
--
-- `hub.core_head_write` keeps, per succeeded `github.push`, `github.rebase` or `github.create_branch` of a session, the
-- head it published in a listed core repository (`agent_hub.automerge.heads`): the repository, the branch, the head
-- and the head the branch was at before (`before_sha`; `created` for a write that created the branch, neither when the
-- device could not name it), as the device named them with the operation's `succeeded` transition. A row is never
-- changed or deleted.
--
-- `hub.core_head_chain` follows the heads of a branch back from one head over `before_sha` to the write that created
-- the branch and answers the tasks of every write on that way, or null when the way breaks: a head no row names, a
-- row that names no head before, or more than 200 writes. A merge owner's exemption
-- (`agent_hub.automerge.owners.HEAD_OWN`) holds only while every task it answers is a task of such a person and no
-- task of anybody else wrote to the branch since the pull request was opened: the hub's own record proves who wrote
-- every head since the branch was created, the absence of a record proves nothing. A function of its own, so the
-- estimate of none of the many statements that ask it passes `jit_above_cost`; its one query is planned once per
-- connection (PL/pgSQL keeps the plan).
--
-- `hub.merge_request.owner_exempt` marks a request whose last assessment lifted a merge owner's exemption: the
-- executor checks that person's authority again right before the write and at every look at it in GitHub's merge queue
-- (`agent_hub.merging.executor`).
--
-- Additive: the previous hub code neither reads nor writes the table, the function or the column, whose default is
-- false. No row comes from before: no record of the hub names the head of a write before this migration (parameters
-- and results of operations are sealed, involvement rows name no head), so a pull request open at the rollout has no
-- proven head and keeps everybody's rules.

CREATE TABLE hub.core_head_write (
  operation_id  uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  task_id       uuid        NOT NULL,
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  branch        text        NOT NULL CHECK (octet_length(branch) BETWEEN 1 AND 255),
  head_sha      text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  before_sha    text        CHECK (before_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  created       boolean     NOT NULL DEFAULT false,
  at            timestamptz NOT NULL,
  CHECK (NOT created OR before_sha IS NULL)
);

CREATE INDEX core_head_write_branch ON hub.core_head_write (repo_id, branch, at) INCLUDE (task_id);
CREATE INDEX core_head_write_head ON hub.core_head_write (repo_id, head_sha) INCLUDE (branch, task_id, before_sha, created);

ALTER TABLE hub.merge_request ADD COLUMN owner_exempt boolean NOT NULL DEFAULT false;

REVOKE ALL ON hub.core_head_write FROM PUBLIC;
GRANT SELECT, INSERT ON hub.core_head_write TO {writer};

CREATE FUNCTION hub.core_head_chain(repo uuid, ref text, head text) RETURNS uuid[]
  LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  RETURN (
    WITH RECURSIVE way (sha, depth) AS (
      SELECT head, 0
      UNION
      SELECT x.before_sha, way.depth + 1 FROM way JOIN hub.core_head_write x
        ON x.repo_id = repo AND x.head_sha = way.sha
      WHERE x.branch = ref AND x.before_sha IS NOT NULL AND x.before_sha <> way.sha AND way.depth < 200
    ), w AS (
      SELECT x.task_id, x.head_sha, x.before_sha, x.created FROM hub.core_head_write x
      WHERE x.repo_id = repo AND x.head_sha IN (SELECT sha FROM way) AND x.branch = ref
    )
    SELECT CASE WHEN (SELECT max(depth) FROM way) < 200
      AND NOT EXISTS (SELECT 1 FROM way WHERE NOT EXISTS (SELECT 1 FROM w
        WHERE w.head_sha = way.sha AND (w.created OR w.before_sha <> way.sha)))
      AND NOT EXISTS (SELECT 1 FROM w WHERE NOT w.created AND w.before_sha IS NULL)
      THEN (SELECT array_agg(DISTINCT w.task_id) FROM w) END
  );
END
$$;
REVOKE ALL ON FUNCTION hub.core_head_chain(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_head_chain(uuid, text, text) TO {writer};
