-- 20261229214500_core_default_head_confirmed: a line of the default branch begins only from a head the hub's read confirmed, and any doubt about the order of the deliveries ends it (ADR-695 addendum of 2026-12-29, Review 2 of #4414)
-- requires: 20261229160000_core_default_head
--
-- `20261229160000_core_default_head` began a new line with any delivery that did not continue the newest row: after a
-- forced push back from B to A, a delayed delivery C->B began a line at B, a head GitHub's branch no longer has, and
-- a proof measured against B counted again. Only one rule decides now (`agent_hub.automerge.heads`):
--
-- - a delivery continues the line only when it is plain (not forced, a head left), its `before` is exactly the head of
--   the repository's newest row, that row lies on a line of the branch the repository names as default, and GitHub's
--   time of the push (`repository.pushed_at`) is not older than the newest time kept (`stamp`, a running maximum);
-- - every other delivery adds a row with `line` null: the doubt. A doubt row never begins a line;
-- - a line begins only with a row of the hub's background read (`read`), when that read, started after the repository's
--   newest row, found the default branch at the very head that newest row names (two observations agree and no
--   delivery came in between); a read that finds another head adds a doubt row with that head, which the next read
--   confirms. Its `stamp` is the read's time plus a margin, so a delayed delivery of a push older than the read cannot
--   continue the line it began.
--
-- `hub.core_default_line` answers the current line: the line of the newest row, while that row names a head and the
-- branch `hub.core_repo` names as default, the row that began the line is a read, and GitHub's list of deliveries names
-- no push of the repository the hub missed since a minute before that read (`hub.gh_delivery_gap`, as
-- `agent_hub.ghmirror.losses.newest` asks it). `hub.core_head_chain` counts a proof's `base_sha` only on that line, by
-- one probe of the new index (`repo_id`, `sha`).
--
-- Every line kept so far began with a delivery, so none counts after this migration; the first read of each
-- repository's default branch that finds the head of its newest row begins its line again.

ALTER TABLE hub.core_default_head ALTER COLUMN line DROP NOT NULL;
ALTER TABLE hub.core_default_head ADD COLUMN read boolean NOT NULL DEFAULT false;
ALTER TABLE hub.core_default_head ADD COLUMN stamp bigint;

DROP INDEX hub.core_default_head_line;
CREATE INDEX core_default_head_sha ON hub.core_default_head (repo_id, sha) INCLUDE (line);

CREATE FUNCTION hub.core_default_line(repo uuid) RETURNS bigint
  LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  RETURN (
    SELECT c.line FROM (
      SELECT d.branch, d.sha, d.line FROM hub.core_default_head d WHERE d.repo_id = repo ORDER BY d.id DESC LIMIT 1
    ) c
    JOIN hub.core_repo r ON r.id = repo AND r.default_branch = c.branch
    JOIN hub.core_default_head b ON b.id = c.line AND b.repo_id = repo AND b.read
    WHERE c.sha IS NOT NULL AND COALESCE(GREATEST(
      (SELECT g.delivered_at FROM hub.gh_delivery_gap g WHERE g.repository_id = r.github_id AND g.event = 'push'
        AND g.closed_by IS DISTINCT FROM 'stored' AND g.reason <> 'owner'
        ORDER BY g.repository_id DESC, g.event DESC, g.delivered_at DESC LIMIT 1),
      (SELECT g.delivered_at FROM hub.gh_delivery_gap g WHERE g.repository_id = r.github_id AND g.event IS NULL
        AND g.closed_by IS DISTINCT FROM 'stored' AND g.reason <> 'owner'
        ORDER BY g.repository_id DESC, g.event DESC, g.delivered_at DESC LIMIT 1),
      (SELECT g.delivered_at FROM hub.gh_delivery_gap g WHERE g.repository_id IS NULL AND g.event = 'push'
        AND g.closed_by IS DISTINCT FROM 'stored' AND g.reason <> 'owner'
        ORDER BY g.repository_id DESC, g.event DESC, g.delivered_at DESC LIMIT 1),
      (SELECT g.delivered_at FROM hub.gh_delivery_gap g WHERE g.repository_id IS NULL AND g.event IS NULL
        AND g.closed_by IS DISTINCT FROM 'stored' AND g.reason <> 'owner'
        ORDER BY g.repository_id DESC, g.event DESC, g.delivered_at DESC LIMIT 1)
    ) < b.at - interval '1 minute', true)
  );
END
$$;

REVOKE ALL ON FUNCTION hub.core_default_line(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_default_line(uuid) TO {writer};

CREATE OR REPLACE FUNCTION hub.core_head_chain(repo uuid, ref text, head text) RETURNS uuid[]
  LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  kept_line bigint := hub.core_default_line(repo);
BEGIN
  IF kept_line IS NULL THEN
    RETURN NULL;
  END IF;
  RETURN (
    WITH RECURSIVE proof (sha) AS (
      SELECT head
      UNION ALL
      SELECT b.sha FROM proof CROSS JOIN LATERAL (
        SELECT x.boundaries FROM hub.core_head_write x
        WHERE x.repo_id = repo AND x.head_sha = proof.sha AND x.boundaries IS NOT NULL
          AND EXISTS (SELECT 1 FROM hub.core_default_head d WHERE d.repo_id = repo AND d.sha = x.base_sha
            AND d.line = kept_line)
        ORDER BY x.at DESC, x.operation_id DESC LIMIT 1
      ) n CROSS JOIN LATERAL unnest(n.boundaries) AS b (sha)
    ) CYCLE sha SET looped USING way, bounded AS MATERIALIZED (
      SELECT sha, looped FROM proof LIMIT 201
    ), w AS (
      SELECT DISTINCT ON (x.head_sha) x.task_id, x.head_sha FROM hub.core_head_write x
      WHERE x.repo_id = repo AND x.head_sha IN (SELECT sha FROM bounded) AND x.boundaries IS NOT NULL
        AND EXISTS (SELECT 1 FROM hub.core_default_head d WHERE d.repo_id = repo AND d.sha = x.base_sha
          AND d.line = kept_line)
      ORDER BY x.head_sha, x.at DESC, x.operation_id DESC
    )
    SELECT CASE WHEN (SELECT count(*) FROM bounded) <= 200
      AND NOT EXISTS (SELECT 1 FROM bounded WHERE looped)
      AND NOT EXISTS (SELECT 1 FROM bounded WHERE NOT EXISTS (SELECT 1 FROM w WHERE w.head_sha = bounded.sha))
      THEN (SELECT array_agg(DISTINCT w.task_id) FROM w) END
  );
END
$$;
