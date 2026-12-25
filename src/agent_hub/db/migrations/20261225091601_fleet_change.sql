-- 20261225091601_fleet_change: the change count of the tables the fleet's answer reads, so a kept answer is handed out only while none of them changed
-- requires: 20261222222426_work_placement
--
-- `GET /v1/platform/fleet` hands out an answer built outside the request (`agent_hub.platform.routes.fleet_for`,
-- ADR-1191 section 7). A kept answer may go to a reader only while nothing it shows changed since its build began,
-- also when the change came from a writer outside the hub's requests: the runners' metrics through the outbox, the
-- jobs, another hub process, a repair by hand. The database's log position is no such signal: every signed request
-- writes its nonce (`agent_hub.http.nonces`), the read log and the audit write too, and none of that changes the
-- fleet. So this counts the changes of exactly the tables the answer reads (`agent_hub.platform.fleet.FLEET_TABLES`,
-- the tables of every statement of a build, read from the database's statement log):
--
-- - The number of changes is the sum of `hub.fleet_change_count` (the folded total, one row) and
--   `hub.fleet_change_delta` (the changes not folded yet). The statement trigger `<table>_fleet_change` of every
--   insert, update, delete and truncate of such a table only INSERTs a new delta row: no writer updates or locks a
--   shared row, so two writers never wait for each other's counts and no new deadlock can arise (the reason of
--   `20261222182519_session_active_order`, whose fold this one follows). A statement that changes no row counts as
--   well; that costs one more build of the fleet, never a stale answer.
-- - The count is transactional: a reader's single statement sees exactly the changes committed before it, so a reader
--   whose count is higher than the one a kept answer's build read first gets a newer build. A sequence would not do:
--   its values are taken before the commit, so a build could see a number whose change it does not see yet.
-- - The job `platform.fleet_changes` calls `hub.fleet_change_fold()` every 10 s: in one transaction it deletes the
--   delta rows it sees and adds their sum to the total, under an advisory lock; the sum stays the same.
-- - A restore (`agent_hub.restoring`) counts nothing: the restored hub starts with no kept answer. Both tables are
--   derived (`agent_hub.storage.history` class 3c), no export carries them. The functions run with the owner's
--   rights, so the hub code reads the count but cannot write it.
--
-- The previous hub code runs on this schema unchanged: it neither writes nor reads the new tables, and the triggers
-- count its writes. `CREATE TRIGGER` takes `SHARE ROW EXCLUSIVE` on each table for the migration run's transaction;
-- the hub is stopped while it migrates (runbooks/platform-release.md steps 4 and 5). IDs and numbers only.

CREATE TABLE hub.fleet_change_count (
  id      boolean PRIMARY KEY DEFAULT true CHECK (id),
  changes bigint  NOT NULL CHECK (changes >= 0)
);
INSERT INTO hub.fleet_change_count (id, changes) VALUES (true, 0);

CREATE TABLE hub.fleet_change_delta (
  id      bigint  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  changes integer NOT NULL CHECK (changes > 0)
);

CREATE FUNCTION hub.fleet_change() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
    INSERT INTO hub.fleet_change_delta (changes) VALUES (1);
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.fleet_change() FROM PUBLIC;

CREATE TRIGGER access_decision_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.access_decision
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER access_limit_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.access_limit
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER central_certificate_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE
  ON hub.central_certificate FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER ci_vm_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.ci_vm
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER core_pull_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.core_pull
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER core_repo_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.core_repo
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER device_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.device
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER device_load_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.device_load
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER device_presence_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.device_presence
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER device_vm_queue_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.device_vm_queue
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER metric_latest_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.metric_latest
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER metric_sample_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.metric_sample
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER operation_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.operation
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER org_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.org
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER org_member_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.org_member
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER reservation_counter_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE
  ON hub.reservation_counter FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER session_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.session
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER test_vm_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.test_vm
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER vm_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.vm
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER wg_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.wg
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER work_placement_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.work_placement
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER work_start_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON hub.work_start
  FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();
CREATE TRIGGER workvm_assignment_fleet_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE
  ON hub.workvm_assignment FOR EACH STATEMENT EXECUTE FUNCTION hub.fleet_change();

-- The fold of the job `platform.fleet_changes`: the delta rows its snapshot sees go into the total in one
-- transaction; the number of folded delta rows, or -1 when another fold holds the lock.
CREATE FUNCTION hub.fleet_change_fold() RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  folded integer;
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtextextended('hub.fleet_change_fold', 0)) THEN
    RETURN -1;
  END IF;
  WITH moved AS (DELETE FROM hub.fleet_change_delta RETURNING changes),
    written AS (UPDATE hub.fleet_change_count
      SET changes = changes + (SELECT COALESCE(sum(m.changes), 0) FROM moved m) WHERE id RETURNING 1)
  SELECT count(*) INTO folded FROM moved;
  RETURN folded;
END
$$;
REVOKE ALL ON FUNCTION hub.fleet_change_fold() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.fleet_change_fold() TO {writer};

REVOKE ALL ON hub.fleet_change_count FROM PUBLIC;
GRANT SELECT ON hub.fleet_change_count TO {writer};
REVOKE ALL ON hub.fleet_change_delta FROM PUBLIC;
GRANT SELECT ON hub.fleet_change_delta TO {writer};
