-- 20270101030500_core_branch_lock_order: the tables the next migrations change are locked together, in no order
-- requires: 20261231070500_core_branch_red
-- requires: 20261230133000_hub_ci_controller
-- requires: 20261231214800_merge_constraints_state
--
-- All pending migrations run in one transaction, which keeps every lock to its end. On the schema before them they
-- take, one after the other, locks that hold up a running hub on twelve tables:
--
-- - `auto_merge_state` (20270101030518_auto_merge_files_unread);
-- - `core_branch_red`, `core_branch_red_cause`, `core_repo` (20270101073000_core_branch_stored_figures; `core_repo` also
--   20270101172000_core_repo_worked);
-- - `ci_head`, `ci_check` (20270101124500_ci_check_base; `ci_head` also 20270101171500_ci_head_basis);
-- - `community_member`, `community_message` (20270101140428_community_reader);
-- - `session_ping`, whose rows 20270101164500_step_wake_asleep writes;
-- - `wg_merge_constraints` and the rows of `wg_merge_constraints_state` (20270101170400_merge_constraints_repair_waits,
--   20270101170500_merge_constraints_kept_follow_selected);
-- - `row_history` (20270101172500_alert_period_end), which every write of a table with a history writes too.
--
-- A running hub takes them in orders of its own - the summary of the repositories reads `core_repo` before the red
-- phases, the queue of the checks reads `ci_head` before `core_repo`, a new assignee of a pull request writes
-- `row_history` and then reads `core_repo` -, so each could wait for the other until PostgreSQL aborts the migration or
-- the request.
--
-- Therefore all of them are locked together here, before the first of these changes, each as strongly as the strongest
-- of them needs it, and none is held while another one is awaited. The two tables of which only rows are written are
-- held against every writer, also one that has only locked a row: a migration that waited for such a row could be
-- awaited by its holder. After 60 seconds, the lock timeout of the migrations, the run ends as `failed lock` and
-- changes nothing. Every other table these migrations only read, which waits for no writer.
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
      LOCK TABLE hub.core_repo, hub.core_branch_red, hub.core_branch_red_cause, hub.auto_merge_state, hub.ci_head,
        hub.ci_check IN ACCESS EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.session_ping, hub.wg_merge_constraints_state IN EXCLUSIVE MODE NOWAIT;
      LOCK TABLE hub.community_member, hub.community_message, hub.wg_merge_constraints, hub.row_history
        IN SHARE ROW EXCLUSIVE MODE NOWAIT;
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
