-- 20261230100000_core_default_ancestry: a merge owner's head proof counts against the default branch only as GitHub's own answers of the hub's reads name it, per base, not as a line rebuilt from deliveries (ADR-695 addendum of 2026-12-30, Review 2 of #4440)
-- requires: 20261229214500_core_default_head_confirmed
--
-- `20261229160000_core_default_head` and `20261229214500_core_default_head_confirmed` rebuilt the default branch's
-- history from webhook deliveries, clocks and rows (`hub.core_default_head`, `hub.core_default_line`). Review 2 of #4440
-- found three more ways in which a proof counted against a head the branch no longer had: rows the hub wrote before that
-- migration or during its rollout, a gap judged by GitHub's clock, and a repository created again under the same name.
-- The hub no longer derives ancestry; GitHub answers it (`agent_hub.automerge.heads`):
--
-- - the first page of every reconciliation (`agent_hub.pulls.reader`) asks GitHub whether the tip of the default branch
--   the hub kept and a few bases the proofs of the open pull requests rest on (`heads.wanted`, at most
--   `heads.BASES_PER_READ`) are contained in the default branch (`defaultBranchRef.compare(headRef:)`: `BEHIND` or
--   `IDENTICAL`, nothing ahead, compared with exactly the tip the same answer names; GitHub's REST compare for what that
--   left unanswered). `hub.core_default_answer` keeps one answer per repository and base: when a walk or a push last
--   named it (`wanted_at`), the number of the lowest open pull request whose walk named it (`number`, null when only a
--   push did) and the walk's round (`cycle`), the start of the newest kept read that asked it (`asked_at`) and of the
--   newest that found it contained (`contained_at`, null once a read found it outside), and when it may be asked again
--   (`due_at`: at once after an answer, ever later after none or one outside). At most `heads.ANSWERS_MAX` rows per
--   repository stay: those a walk named in the last two rounds and of the lowest pull requests;
-- - `hub.core_repo` keeps the newest kept read: when it began (`ancestry_read_at`), GitHub's ID of the repository
--   (`ancestry_github_id`), the default branch (`ancestry_branch`) and its tip (`ancestry_tip`), where the next walk of
--   the open pull requests goes on (`ancestry_cursor`) and the walk's round (`ancestry_cycle`). A read is kept when it
--   confirmed the chain (it began after that read, asked exactly that tip and found it contained in the tip it found, or
--   the same tip) or broke it; a read that can tell neither keeps nothing;
-- - Git ancestry does not change: an answer stays true while the chain of confirmed tips is unbroken, so a sign that the
--   branch may have gone back only suspends the answers (`ancestry_doubt_at`, the hub's time of the newest one) until a
--   read that began a minute later confirms the chain; only a read that breaks it (the kept tip not contained in the
--   tip it found, another GitHub ID or default branch) voids them for good (`ancestry_void_at`). The signs: a push to
--   the default branch that is not a plain forward push (forced, deleted, created, without a head before), a push whose
--   repository has another GitHub ID, a row in doubt of the hub of before, a read that broke the chain, the reader's
--   pass once the newest kept read is older than `heads.MAX_AGE_S`, and every gap of a push the hub never stored of the
--   repository's GitHub ID or of none (`hub.gh_delivery_gap`, by `listed_at`, the hub's time the ledger found it);
-- - `hub.core_default_since` answers from when an answer counts: never while there is no kept read, it is of another
--   GitHub ID or default branch than the repository has now, or began less than a minute (`heads.STALE_S`: a replica's
--   answer may be that much older than the read) after the newest sign or gap; otherwise after the newest break.
--   `hub.core_head_chain` counts a row's `base_sha` only when its answer found it contained in a read that began after
--   that. Only the hub's clock is compared with the hub's clock.
--
-- Rollout: no row of `hub.core_default_head` is read any more, so no row of the old hub counts, whenever it was written.
-- While the old hub still writes, a row it adds in doubt (`line` null) sets `ancestry_doubt_at` (trigger
-- `core_default_head_doubt`), so a forced push it alone received suspends the answers as the new hand-off would. The old
-- hub's `hub.core_default_line` and the table stay until no hub of before runs. The old hub writes no answer, so until
-- the new hub's reads of a repository answer no proof counts there (fail closed). The new table starts empty.
--
-- A gap counts for the repository whose GitHub ID it names and, when it names none, for every repository: the ledger
-- keeps no name, and its `hook` is the App's one webhook, so a gap without an ID cannot be placed, and nobody outside
-- can make one (a push names its repository). A gap of an ID no repository of the hub has counts for none, so a push to
-- another repository of any installation cannot hold the owner's proofs. The index `gh_delivery_gap_listed_push`
-- serves the probe of the gaps by `listed_at`; the gaps are the refused and failed deliveries of a few days, so it is
-- built at once (as `20261227103500_github_delivery_lost` did).

ALTER TABLE hub.core_repo ADD COLUMN ancestry_read_at timestamptz;
ALTER TABLE hub.core_repo ADD COLUMN ancestry_github_id bigint CHECK (ancestry_github_id > 0);
ALTER TABLE hub.core_repo ADD COLUMN ancestry_branch text CHECK (char_length(ancestry_branch) BETWEEN 1 AND 255);
ALTER TABLE hub.core_repo ADD COLUMN ancestry_tip text CHECK (ancestry_tip ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$');
ALTER TABLE hub.core_repo ADD COLUMN ancestry_doubt_at timestamptz;
ALTER TABLE hub.core_repo ADD COLUMN ancestry_void_at timestamptz;
ALTER TABLE hub.core_repo ADD COLUMN ancestry_cursor integer CHECK (ancestry_cursor > 0);
ALTER TABLE hub.core_repo ADD COLUMN ancestry_cycle integer CHECK (ancestry_cycle > 0);

DROP TRIGGER core_repo_history ON hub.core_repo;
CREATE TRIGGER core_repo_history AFTER UPDATE OR DELETE ON hub.core_repo
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'read_at,reconciled_at,ancestry_read_at,ancestry_github_id,ancestry_branch,ancestry_tip,ancestry_doubt_at,ancestry_void_at,ancestry_cursor,ancestry_cycle');

CREATE TABLE hub.core_default_answer (
  org_id       uuid        NOT NULL,
  repo_id      uuid        NOT NULL REFERENCES hub.core_repo (id) ON DELETE CASCADE,
  base         text        NOT NULL CHECK (base ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  wanted_at    timestamptz NOT NULL,
  number       integer     CHECK (number > 0),
  cycle        integer     NOT NULL DEFAULT 0 CHECK (cycle >= 0),
  asked_at     timestamptz,
  contained_at timestamptz,
  due_at       timestamptz,
  PRIMARY KEY (repo_id, base),
  CHECK (contained_at <= asked_at)
);

CREATE INDEX core_default_answer_due ON hub.core_default_answer (repo_id, number NULLS FIRST, due_at NULLS FIRST, base)
  INCLUDE (contained_at);

REVOKE ALL ON hub.core_default_answer FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.core_default_answer TO {writer};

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

CREATE FUNCTION hub.core_default_since(repo uuid) RETURNS timestamptz
  LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT CASE
    WHEN r.ancestry_read_at IS NULL OR r.ancestry_github_id IS DISTINCT FROM r.github_id
      OR r.ancestry_branch IS DISTINCT FROM r.default_branch THEN 'infinity'::timestamptz
    WHEN r.ancestry_read_at < r.ancestry_doubt_at + interval '60 seconds' THEN 'infinity'::timestamptz
    WHEN EXISTS (
      SELECT 1 FROM hub.gh_delivery_gap g
      WHERE (g.event = 'push' OR g.event IS NULL) AND g.listed_at > r.ancestry_read_at - interval '60 seconds'
        AND g.closed_by IS DISTINCT FROM 'stored' AND g.reason <> 'owner'
        AND (g.repository_id IS NULL OR g.repository_id = r.github_id)
    ) THEN 'infinity'::timestamptz
    ELSE COALESCE(r.ancestry_void_at, '-infinity'::timestamptz)
  END
  FROM hub.core_repo r WHERE r.id = repo
$$;
REVOKE ALL ON FUNCTION hub.core_default_since(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_default_since(uuid) TO {writer};

CREATE OR REPLACE FUNCTION hub.core_head_chain(repo uuid, ref text, head text) RETURNS uuid[]
  LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  since timestamptz;
BEGIN
  since := hub.core_default_since(repo);
  IF since IS NULL OR since = 'infinity'::timestamptz THEN
    RETURN NULL;
  END IF;
  RETURN (
    WITH RECURSIVE proof (sha, task_id, boundaries) AS (
      SELECT head, n.task_id, n.boundaries FROM (SELECT) s LEFT JOIN LATERAL (
        SELECT x.task_id, x.boundaries FROM hub.core_head_write x
        WHERE x.repo_id = repo AND x.head_sha = head AND x.boundaries IS NOT NULL
          AND EXISTS (SELECT 1 FROM hub.core_default_answer a
            WHERE a.repo_id = repo AND a.base = x.base_sha AND a.contained_at > since)
        ORDER BY x.at DESC, x.operation_id DESC LIMIT 1
      ) n ON true
      UNION ALL
      SELECT b.sha, n.task_id, n.boundaries FROM proof CROSS JOIN LATERAL unnest(proof.boundaries) AS b (sha)
      LEFT JOIN LATERAL (
        SELECT x.task_id, x.boundaries FROM hub.core_head_write x
        WHERE x.repo_id = repo AND x.head_sha = b.sha AND x.boundaries IS NOT NULL
          AND EXISTS (SELECT 1 FROM hub.core_default_answer a
            WHERE a.repo_id = repo AND a.base = x.base_sha AND a.contained_at > since)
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
