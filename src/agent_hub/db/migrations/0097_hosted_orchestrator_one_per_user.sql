-- 0097_hosted_orchestrator_one_per_user: the database holds at most one hosted orchestrator per user (ADR-763
-- section 2; follow-up of 0088_hosted_orchestrator_tasks).
--
-- Since ADR-763 the hub creates a user's hosted orchestrator only while the user has none (`agents.hosted.check_new`
-- under the user's lock). The unique index `hosted_orchestrator_task_one_per_user` on `user_id` makes the database
-- refuse a second row as well, whatever the code path; `agents.hosted.mark` answers that refusal with `409
-- orchestrator_unavailable`, reason `exists`. Measured read-only on the production hub database `agent_hub` on
-- 2026-12-08 (around 05:00 UTC; 0088 applied there): 4 rows of 4 users, no user with more than one row, so nothing is
-- cleaned up. A hub whose schema is still before 0088 gets 0088 and this migration in one run; 0088 copies one row per
-- user, so there the check cannot fail.
--
-- A user with more than one row at deploy time makes this migration fail on purpose, never skip: the hub never deletes
-- or chooses such rows by itself (KONZEPT E-66; ADR-763 section 4 leaves them to the owner). The DO block raises its
-- own `unique_violation` with the number of affected users before any index is tried; that message reaches only the
-- PostgreSQL server log, because `agent-hub migrate` prints no database text: it ends with `failed migrate` and exit
-- code 1, its transaction applies nothing (also no earlier pending migration of the same run), and the deploy stops
-- until the owner decided.
--
-- Additive: no column changes, no row changes; the index `hosted_orchestrator_task_user` of 0088 stays. The hub code of
-- the previous release never runs on the indexed schema: the release stops the old hub before `agent-hub migrate` and
-- starts an older version only after the database is restored to its state before the migration
-- (docs/platform/runbooks/platform-release.md). The previous release may be the hub of ADR-432 section 7 (from 0088
-- until ADR-763), which adds a further row of a user at each creation: a second row it writes between the measurement
-- and the deploy makes this migration stop the deploy, as intended. Code before 0088 does not know this table, and code since ADR-763
-- writes a row only after `check_new` under the user's lock.

DO $$
DECLARE
  affected bigint;
BEGIN
  SELECT count(*) INTO affected
    FROM (SELECT user_id FROM hub.hosted_orchestrator_task GROUP BY user_id HAVING count(*) > 1) several;
  IF affected > 0 THEN
    RAISE EXCEPTION 'hub.hosted_orchestrator_task: users with more than one row: %; the owner decides (ADR-763 section 4)',
      affected USING ERRCODE = 'unique_violation';
  END IF;
END
$$;

CREATE UNIQUE INDEX hosted_orchestrator_task_one_per_user ON hub.hosted_orchestrator_task (user_id);
