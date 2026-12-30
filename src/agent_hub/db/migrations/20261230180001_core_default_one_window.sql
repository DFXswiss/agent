-- 20261230180001_core_default_one_window: the answers of the default branch's ancestry wait two minutes after every sign by two clocks, a lost push closed as stored stays a sign, and every open pull request gets its turn (ADR-695 addendum of 2026-12-30, follow-up of #4526, points S1, S2 and R1)
-- requires: 20261230180000_core_default_gap_any_reason
--
-- S1. `hub.core_default_since` of `20261230180000_core_default_gap_any_reason` left out every gap the ledger closed as
-- `stored`: the redelivery arrived, so the relay's hand-off would keep its signs. But the ledger closes the gap when the
-- delivery is stored, before the relay hands it on; in between neither the gap nor a sign counted, and an old proof
-- held again across a lost forced push. A delivery of an `app` hook is never handed on before ADR-2032 S5, so its sign
-- never came at all. Now the closing itself is a sign: a gap closed as `stored` counts from its `closed_at`, the hub's
-- time the ledger closed it, as an open gap counts from its `listed_at`. A read that began two minutes after that time
-- answers the state that includes the push, whether the relay has handed it on or not.
--
-- S2. The function compared the newest kept read's start (the reader's clock) with a sign (the clock of the hand-off,
-- the ledger or the decision) plus one minute, though ADR-695 lets the clocks of the hub's processes go apart by a
-- minute: a reader 45 seconds ahead lifted a sign after 15 real seconds, inside the minute of a stale answer of GitHub.
-- Every comparison of a read's start with a sign or a gap now adds the minute of the two clocks (`heads.WINDOW_S` =
-- `heads.STALE_S` + `heads.SKEW_S` = 120 seconds). The rest of the function is unchanged.
--
-- R1. `hub.core_default_answer` keeps when each base was named first (`named_at`, the hub's time; never changed after),
-- so the read's turn `waited` (`heads.LANES`) asks the base that became due longest ago, by `due_at` or, never asked,
-- by `named_at`: the index `core_default_answer_waited` serves that one range in that order, with the columns its
-- filter reads.
--
-- Rollout: the previous hub code calls the function by the same name and signature, so it counts the stored gaps and
-- the longer window too from this migration on; that only suspends more answers (fail closed), until a read that began
-- two minutes after the sign confirms the chain. The previous hub inserts no `named_at`: such a row waits first in the
-- turn `waited` (NULLS FIRST), which only asks it sooner. The previous hub's expiry sets the doubt a minute before its
-- pass, which needs a read that began a minute after the pass now: one read more, never one less. The index
-- `gh_delivery_gap_stored_push` serves the probe of the stored gaps by `closed_at`; the gaps are the refused and failed
-- deliveries of a few days, so it is built at once, as `20261230100000_core_default_ancestry` did. No row changes (E-66).

ALTER TABLE hub.core_default_answer ADD COLUMN named_at timestamptz;

CREATE INDEX core_default_answer_waited ON hub.core_default_answer (repo_id, (COALESCE(due_at, named_at)) NULLS FIRST, base)
  INCLUDE (contained_at, due_at, cycle, number);

CREATE INDEX gh_delivery_gap_stored_push ON hub.gh_delivery_gap (closed_at)
  WHERE (event = 'push' OR event IS NULL) AND closed_by = 'stored';

CREATE OR REPLACE FUNCTION hub.core_default_since(repo uuid) RETURNS timestamptz
  LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT CASE
    WHEN r.ancestry_read_at IS NULL OR r.ancestry_github_id IS DISTINCT FROM r.github_id
      OR r.ancestry_branch IS DISTINCT FROM r.default_branch THEN 'infinity'::timestamptz
    WHEN r.ancestry_read_at < r.ancestry_doubt_at + interval '120 seconds' THEN 'infinity'::timestamptz
    WHEN EXISTS (
      SELECT 1 FROM hub.gh_delivery_gap g
      WHERE (g.event = 'push' OR g.event IS NULL) AND g.listed_at > r.ancestry_read_at - interval '120 seconds'
        AND (g.repository_id IS NULL OR g.repository_id = r.github_id)
    ) THEN 'infinity'::timestamptz
    WHEN EXISTS (
      SELECT 1 FROM hub.gh_delivery_gap g
      WHERE (g.event = 'push' OR g.event IS NULL) AND g.closed_by = 'stored'
        AND g.closed_at > r.ancestry_read_at - interval '120 seconds'
        AND (g.repository_id IS NULL OR g.repository_id = r.github_id)
    ) THEN 'infinity'::timestamptz
    ELSE COALESCE(r.ancestry_void_at, '-infinity'::timestamptz)
  END
  FROM hub.core_repo r WHERE r.id = repo
$$;
REVOKE ALL ON FUNCTION hub.core_default_since(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_default_since(uuid) TO {writer};
