-- 20261229214500_core_default_head_confirmed: only a head the hub's own read found on the default branch counts for a proof, and any doubt about the order of the deliveries ends the line (ADR-695 addendum of 2026-12-29, Review 2 of #4414, Review 1 of #4440)
-- requires: 20261229160000_core_default_head
--
-- `20261229160000_core_default_head` began a new line with any delivery that did not continue the newest row: after a
-- forced push back from B to A, a delayed delivery C->B began a line at B, a head GitHub's branch no longer has, and
-- a proof measured against B counted again. A delivery can never show that its head is still in the branch, so now
-- only the hub's read adds a head a proof may be measured against (`agent_hub.automerge.heads`):
--
-- - a delivery never counts by itself (`read` false). A plain one (not forced, a head left) that starts exactly at the
--   head of the newest row of a line of the default branch, with GitHub's time of the push (`repository.pushed_at`)
--   newer than the newest time kept (`stamp`), keeps the line (`line` its ID), its head waiting: the heads counted so
--   far stay valid. Every other delivery adds a row with `line` null, the doubt, which ends the line; its `sha` is
--   null when the delivery names no time or one older than `stamp` (known to be out of order);
-- - heads count only up to a row of the hub's background read (`read`) that began at least a minute after the
--   repository's newest row and still found that row the newest under the repository's lock: it found the default
--   branch at the newest row's head (the same line goes on, with the waiting heads before it, each the parent side of
--   a plain push; or a new one begins after a doubt), or at the line's newest read head after doubts that named no
--   head and followed that read directly (the same line goes on); another head adds a row in doubt with it, which the
--   next such read confirms;
-- - `checked` is the ID of the line's newest read row at or before the row, `clean` whether the doubts since then
--   all came from deliveries out of order that named no head (no forced push, no deleted or other branch).
--
-- `hub.core_default_line` answers the current line: the line of the newest row, while that row names a head and the
-- branch `hub.core_repo` names as default, its `checked` row is a read of the same line, and GitHub's list of
-- deliveries names no push of the repository the hub missed since a minute before that read began
-- (`hub.gh_delivery_gap`, as `agent_hub.ghmirror.losses.newest` asks it). `hub.core_head_chain` counts a proof's
-- `base_sha` only as a row of that line up to its `checked` read row, by one probe of the new index (`repo_id`,
-- `sha`). It reads the newest such row of each head of the proof once and keeps that row's task with the head, where
-- it read every head a second time for its task before (the measuring run tr-aa033694d01e of #4440: 105.4 ms for
-- `hubdecide._FINISHED_PULLS`); `line + 0` and `id + 0` keep the planner from walking the repository's rows by `id`
-- (`core_default_head_newest`) for each head instead (tr-6fc3e945df57: 61.9 ms against 8.4 ms for 100 proofs); the
-- heads, the tasks and every refusal stay the same.
--
-- Every row kept so far came from a delivery and has no read row (`checked` null), so no head of it counts after this
-- migration. Such rows look like the rows of a chain (a line, neither `read` nor `clean`): the first read of each
-- repository's default branch that begins at least a minute after the row its line began with and finds the head of
-- its newest row continues that line, not a new one, and the line's heads count from then on.

ALTER TABLE hub.core_default_head ALTER COLUMN line DROP NOT NULL;
ALTER TABLE hub.core_default_head ADD COLUMN read boolean NOT NULL DEFAULT false;
ALTER TABLE hub.core_default_head ADD COLUMN stamp bigint;
ALTER TABLE hub.core_default_head ADD COLUMN checked bigint CHECK (checked <= id);
ALTER TABLE hub.core_default_head ADD COLUMN clean boolean NOT NULL DEFAULT false;

DROP INDEX hub.core_default_head_line;
CREATE INDEX core_default_head_sha ON hub.core_default_head (repo_id, sha) INCLUDE (line, id);

CREATE FUNCTION hub.core_default_line(repo uuid) RETURNS bigint
  LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  RETURN (
    SELECT n.line FROM (
      SELECT d.branch, d.sha, d.line, d.checked FROM hub.core_default_head d WHERE d.repo_id = repo
      ORDER BY d.id DESC LIMIT 1
    ) n
    JOIN hub.core_repo r ON r.id = repo AND r.default_branch = n.branch
    JOIN hub.core_default_head c ON c.id = n.checked AND c.repo_id = repo AND c.read AND c.line = n.line
    WHERE n.sha IS NOT NULL AND n.line IS NOT NULL AND COALESCE(GREATEST(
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
    ) < c.at - interval '1 minute', true)
  );
END
$$;

REVOKE ALL ON FUNCTION hub.core_default_line(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_default_line(uuid) TO {writer};

CREATE OR REPLACE FUNCTION hub.core_head_chain(repo uuid, ref text, head text) RETURNS uuid[]
  LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  kept_line bigint := hub.core_default_line(repo);
  kept_checked bigint;
BEGIN
  IF kept_line IS NULL THEN
    RETURN NULL;
  END IF;
  kept_checked := (SELECT n.checked FROM hub.core_default_head n WHERE n.repo_id = repo ORDER BY n.id DESC LIMIT 1);
  RETURN (
    WITH RECURSIVE proof (sha, task_id, boundaries) AS (
      SELECT head, n.task_id, n.boundaries FROM (SELECT) s LEFT JOIN LATERAL (
        SELECT x.task_id, x.boundaries FROM hub.core_head_write x
        WHERE x.repo_id = repo AND x.head_sha = head AND x.boundaries IS NOT NULL
          AND EXISTS (SELECT 1 FROM hub.core_default_head d WHERE d.repo_id = repo AND d.sha = x.base_sha
            AND d.line + 0 = kept_line AND d.id + 0 <= kept_checked)
        ORDER BY x.at DESC, x.operation_id DESC LIMIT 1
      ) n ON true
      UNION ALL
      SELECT b.sha, n.task_id, n.boundaries FROM proof CROSS JOIN LATERAL unnest(proof.boundaries) AS b (sha)
      LEFT JOIN LATERAL (
        SELECT x.task_id, x.boundaries FROM hub.core_head_write x
        WHERE x.repo_id = repo AND x.head_sha = b.sha AND x.boundaries IS NOT NULL
          AND EXISTS (SELECT 1 FROM hub.core_default_head d WHERE d.repo_id = repo AND d.sha = x.base_sha
            AND d.line + 0 = kept_line AND d.id + 0 <= kept_checked)
        ORDER BY x.at DESC, x.operation_id DESC LIMIT 1
      ) n ON true
    ) CYCLE sha SET looped USING way, bounded AS MATERIALIZED (
      SELECT task_id, looped FROM proof LIMIT 201
    )
    SELECT CASE WHEN (SELECT count(*) FROM bounded) <= 200
      AND NOT EXISTS (SELECT 1 FROM bounded WHERE looped OR task_id IS NULL)
      THEN (SELECT array_agg(DISTINCT bounded.task_id) FROM bounded) END
  );
END
$$;
