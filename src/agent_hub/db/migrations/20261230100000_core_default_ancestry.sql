-- 20261230100000_core_default_ancestry: a merge owner's head proof counts against the default branch only as GitHub's own answer of the hub's newest read names it, not as a line rebuilt from deliveries (ADR-695 addendum of 2026-12-30, Review 2 of #4440)
-- requires: 20261229214500_core_default_head_confirmed
--
-- `20261229160000_core_default_head` and `20261229214500_core_default_head_confirmed` rebuilt the default branch's
-- history from webhook deliveries, clocks and rows (`hub.core_default_head`, `hub.core_default_line`). Review 2 of #4440
-- found three more ways in which a proof counted against a head the branch no longer had: rows the hub wrote before that
-- migration or during its rollout, a gap judged by GitHub's clock, and a repository created again under the same name.
-- The hub no longer derives ancestry; GitHub answers it (`agent_hub.automerge.heads`):
--
-- - the first page of every reconciliation (`agent_hub.pulls.reader`) asks GitHub, for each `base_sha` the proofs of
--   the repository's open pull requests need (at most `heads.BASES_MAX`), whether it is contained in the default branch
--   (`defaultBranchRef.compare(headRef:)`: `BEHIND` or `IDENTICAL`, nothing ahead, compared with exactly the tip the
--   same answer names). `hub.core_repo` keeps that answer of the newest read: the hub's time the read began
--   (`ancestry_read_at`, before it asked), GitHub's ID of the repository (`ancestry_github_id`, `databaseId`), the
--   default branch (`ancestry_branch`), its tip (`ancestry_tip`) and the bases GitHub named contained
--   (`ancestry_bases`). An older read never replaces a newer one;
-- - `ancestry_doubt_at` is the hub's time of the newest delivery that may mean the default branch went back: a push to
--   it that is not a plain forward push (forced, deleted, created, without a head before) or a push whose repository
--   has another GitHub ID, or a read that names another default branch than the hub kept until then. A plain forward
--   push only adds ancestors and voids nothing;
-- - `hub.core_head_chain` counts a row's `base_sha` only when it is one of `ancestry_bases`, the answer is of the
--   repository's current GitHub ID and default branch, and no doubt and no gap of a push the hub never stored
--   (`hub.gh_delivery_gap`, by `listed_at`, the hub's time the ledger found it) came at or after a minute before the
--   read began (`heads.STALE_S`: a replica's answer may be that much older than the read). Only the hub's clock is
--   compared with the hub's clock. Any doubt means no exemption until the next read, which alone gives the proof again.
--
-- Rollout: no row of `hub.core_default_head` is read any more, so no row of the old hub counts, whenever it was written.
-- While the old hub still writes, a row it adds in doubt (`line` null) sets `ancestry_doubt_at` (trigger
-- `core_default_head_doubt`), so a forced push it alone received voids the answers as the new hand-off would. The old
-- hub's `hub.core_default_line` and the table stay until no hub of before runs. The old hub writes no answer, so until
-- the new hub's first read of a repository no proof counts there (fail closed); that read gives the proof again.
--
-- A gap counts for the repository when it names the repository's GitHub ID, none, or an ID no repository of the hub has
-- (a repository created again under the name has an ID the hub does not know yet; the ledger keeps no name). The index
-- `gh_delivery_gap_listed_push` serves the probe of the gaps by `listed_at`; the gaps are the refused and failed
-- deliveries of a few days, so it is built at once (as `20261227103500_github_delivery_lost` did).

ALTER TABLE hub.core_repo ADD COLUMN ancestry_read_at timestamptz;
ALTER TABLE hub.core_repo ADD COLUMN ancestry_github_id bigint CHECK (ancestry_github_id > 0);
ALTER TABLE hub.core_repo ADD COLUMN ancestry_branch text CHECK (char_length(ancestry_branch) BETWEEN 1 AND 255);
ALTER TABLE hub.core_repo ADD COLUMN ancestry_tip text CHECK (ancestry_tip ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$');
ALTER TABLE hub.core_repo ADD COLUMN ancestry_bases text[] CHECK (cardinality(ancestry_bases) <= 50);
ALTER TABLE hub.core_repo ADD COLUMN ancestry_doubt_at timestamptz;

DROP TRIGGER core_repo_history ON hub.core_repo;
CREATE TRIGGER core_repo_history AFTER UPDATE OR DELETE ON hub.core_repo
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'read_at,reconciled_at,ancestry_read_at,ancestry_github_id,ancestry_branch,ancestry_tip,ancestry_bases,ancestry_doubt_at');

CREATE INDEX gh_delivery_gap_listed_push ON hub.gh_delivery_gap (listed_at)
  WHERE event = 'push' OR event IS NULL;

CREATE FUNCTION hub.core_default_doubted() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  UPDATE hub.core_repo SET ancestry_doubt_at = GREATEST(ancestry_doubt_at, NEW.at) WHERE id = NEW.repo_id;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.core_default_doubted() FROM PUBLIC;

CREATE TRIGGER core_default_head_doubt AFTER INSERT ON hub.core_default_head
  FOR EACH ROW WHEN (NEW.line IS NULL) EXECUTE FUNCTION hub.core_default_doubted();

CREATE OR REPLACE FUNCTION hub.core_head_chain(repo uuid, ref text, head text) RETURNS uuid[]
  LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  kept text[];
BEGIN
  kept := (
    SELECT r.ancestry_bases FROM hub.core_repo r
    WHERE r.id = repo AND r.ancestry_github_id = r.github_id AND r.ancestry_branch = r.default_branch
      AND (r.ancestry_doubt_at IS NULL OR r.ancestry_doubt_at < r.ancestry_read_at - interval '60 seconds')
      AND NOT EXISTS (SELECT 1 FROM hub.gh_delivery_gap g
        WHERE (g.event = 'push' OR g.event IS NULL) AND g.listed_at >= r.ancestry_read_at - interval '60 seconds'
        AND g.closed_by IS DISTINCT FROM 'stored' AND g.reason <> 'owner'
        AND (g.repository_id IS NULL OR g.repository_id = r.github_id
          OR NOT EXISTS (SELECT 1 FROM hub.core_repo o WHERE o.github_id = g.repository_id)))
  );
  IF kept IS NULL OR cardinality(kept) = 0 THEN
    RETURN NULL;
  END IF;
  RETURN (
    WITH RECURSIVE proof (sha, task_id, boundaries) AS (
      SELECT head, n.task_id, n.boundaries FROM (SELECT) s LEFT JOIN LATERAL (
        SELECT x.task_id, x.boundaries FROM hub.core_head_write x
        WHERE x.repo_id = repo AND x.head_sha = head AND x.boundaries IS NOT NULL AND x.base_sha = ANY (kept)
        ORDER BY x.at DESC, x.operation_id DESC LIMIT 1
      ) n ON true
      UNION ALL
      SELECT b.sha, n.task_id, n.boundaries FROM proof CROSS JOIN LATERAL unnest(proof.boundaries) AS b (sha)
      LEFT JOIN LATERAL (
        SELECT x.task_id, x.boundaries FROM hub.core_head_write x
        WHERE x.repo_id = repo AND x.head_sha = b.sha AND x.boundaries IS NOT NULL AND x.base_sha = ANY (kept)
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
