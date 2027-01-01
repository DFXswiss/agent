-- 20270101030500_core_branch_lock_order: the tables the next migrations change are locked together, in no order
-- requires: 20261231070500_core_branch_red
-- requires: 20261230133000_hub_ci_controller
--
-- All pending migrations run in one transaction, which keeps every table it changed locked to its end. On the schema
-- before them these are, in this order, `auto_merge_state` (20270101030518_auto_merge_files_unread),
-- `core_branch_red`, `core_branch_red_cause` and `core_repo` (20270101073000_core_branch_stored_figures) and `ci_head`
-- (20270101171500_ci_head_basis). A running hub reads them the other way round - the summary of the repositories reads
-- `core_repo` before the red phases, the queue of the checks reads `ci_head` before `core_repo` -, so each could wait
-- for the other until PostgreSQL aborts the migration or the request.
--
-- Therefore the five tables are locked together here, before the first of these changes, and none is held while another
-- one is awaited. After 60 seconds, the lock timeout of the migrations, the run ends as `failed lock` and changes
-- nothing. `core_branch` is only read by these migrations, which waits for no writer of it.
--
-- The version is earlier than the time this file was written, on purpose: the locks help only before the first of the
-- migrations named above, which are never edited. Where these have run already, this one runs as a late migration,
-- holds the tables for a moment and changes nothing (ADR-504). It changes no schema in any case.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOOP
    BEGIN
      LOCK TABLE hub.core_repo, hub.core_branch_red, hub.core_branch_red_cause, hub.auto_merge_state, hub.ci_head
        IN ACCESS EXCLUSIVE MODE NOWAIT;
      EXIT;
    EXCEPTION WHEN lock_not_available THEN
      IF clock_timestamp() > last_try THEN
        RAISE;
      END IF;
    END;
    PERFORM pg_sleep(0.02);
  END LOOP;
END
$$;
