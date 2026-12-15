-- 20261214164822_narrow_archives: archive only what the hub must keep: the last checkpoint of a session and unrolled samples, no receipts, no nonces
-- requires: 20261210092541_removed_archives
-- requires: 20261214104832_drop_unneeded_archives
-- requires: 20261214151831_restore_archives
--
-- The owner's decision B of 2026-12-14, verbatim: „der hub speichert alles was der hub bekommt, nicht was local
-- passiert“, „diese Dinge löschen“, „wir müssen aufhören dumme sachen zu speichern, dann reicht die platte locker“
-- (KONZEPT E-66, amendment B of 2026-12-14; ADR-111 addendum B 2026-12-14). Not needed: checkpoint chunks superseded
-- within the same session, outbox receipts (`dfx_key_state` included), request nonces, metric samples that have a
-- rollup. Kept: the last checkpoint of each session, attachments, rollups, metric samples without a rollup.
--
-- From now on the AFTER DELETE triggers of `20261210092541_removed_archives`, which `20261214151831_restore_archives`
-- created again wherever the drop had removed them, copy:
--
-- - `context_chunk` -> `context_chunk_removed`: a chunk unless its object is a complete context checkpoint of a session
--   that a newer complete context checkpoint of the same session supersedes, live or archived (object IDs are UUIDv7
--   of the session's device, ADR-072). The predicate is that of the class `checkpoint-superseded` of
--   `agent-hub storage-cleanup` (`agent_hub.storage.classes.SUPERSEDED`, #1127), inverted. The trigger becomes a
--   deferred constraint trigger: the predicate needs the object in `context_object_removed`, so the decision waits
--   for the commit, when every delete of the transaction is done, whatever the order of the deletes (a chunk deleted
--   before its object) and of the AFTER triggers of a cascade. A live successor is looked up by task, session and ID
--   through the index `context_object_task (task_id, session_id, id DESC) WHERE state = 'complete'`: the hub writes
--   an object's `task_id` and `session_id` from the session's own row (`contexts.store.own_session`), and nothing
--   changes either later, so a session's objects all carry its one task. An archived successor is found through
--   `context_object_removed_session` below. So each deleted chunk costs two index lookups, not a scan of the live
--   table. `context_object.session_id` is NOT NULL, so every archived object of a checkpoint has a session.
--   On DEV and STG a live older checkpoint whose newer one went while the chunk archive was dropped is not archived
--   later either: the newer one's metadata in `context_object_removed` supersedes it.
-- - `metric_sample` -> `metric_sample_removed`: a sample unless the rollup of its 5-minute bucket took it in: it counts
--   for a rollup (`agent_hub.monitoring.rollup.ran`, here on `OLD`) and its `received_at` is at most the new column
--   `metric_rollup.received_through` of that bucket's rollup, the newest `received_at` the rollup pass took in under
--   its late-commit bound: at most the pass's start minus `LATE_COMMIT_SECONDS`
--   (`agent_hub.monitoring.rollup.TAKEN_IN_THROUGH`), since `received_at` is the start of the inserting transaction,
--   not its commit. A rollup written before this column (NULL) counts as not known: the sample is copied. So a work VM sample that did not run, a sample that arrived after its bucket's rollup became final (a
--   stalled pass included) and a sample of a bucket without a rollup are copied; #1127's class
--   `sample-unrolled-expired` keeps them 90 days.
-- - `metric_rollup` -> `metric_rollup_removed`: every rollup, as before, now with `received_through` (the archive gets
--   the column, so it stays the twin of its live table).
-- - `outbox_receipt`, `request_nonce`: nothing; the trigger and its function are dropped, the archive table stays and
--   this migration deletes none of its rows (`20261215011719_empty_six_archives` emptied it once, #1256; later rows
--   the classes `receipt-archive` and `nonce-archive` of #1127 remove).
-- - `attachment_object`, `attachment_chunk`, `context_object`: unchanged.
--
-- No stored row is deleted by this migration, no audit row is touched. It refuses to run unless
-- `20261214151831_restore_archives` is applied: `agent-hub migrate` checks a `requires` line only against the files,
-- and applies an older pending ID after a newer applied one (ADR-504 section 3), so a restore applied after this
-- migration would bring the six full-copy triggers back. With this check this migration is never applied before the
-- restore, so the restore is never applied after it.
--
-- Database states (the chain by ID: the drop `20261214104832`, the restore `20261214151831`, this migration, then
-- `20261215011719_empty_six_archives` of #1256, merged and released before this migration):
--
-- - production (drop recorded without running by `agent_hub.db.migrate.RECORDED_ONLY`, #1224; restore applied;
--   `20261215011719_empty_six_archives` emptied the six archives at 03:40 UTC on 2026-12-15, the owner's decision of
--   2026-12-15, and the full-copy triggers refill them since): this migration arrives late, `agent-hub migrate`
--   applies this older ID after the newer applied one (ADR-504 section 3); it narrows the copy triggers and deletes
--   none of the rows taken since the emptying;
-- - DEV and STG (the drop ran before the restore existed): the restore created the archives empty, and
--   `20261215011719_empty_six_archives` is applied there too; this migration arrives late in the same way;
-- - a fresh database: this migration before `20261215011719_empty_six_archives`, with the same result: the emptying
--   touches only archive rows and no trigger function, this migration deletes no row.
--
-- Idempotent: each step looks at the catalog first; a second run changes no trigger and takes no lock on a live table.
--
-- Locks: no live table is rewritten or scanned. ADD COLUMN without a default changes only the catalog of
-- `metric_rollup` and `metric_rollup_removed` (ACCESS EXCLUSIVE for that moment). Replacing a trigger function takes no
-- table lock. DROP TRIGGER and CREATE CONSTRAINT TRIGGER hold the ACCESS EXCLUSIVE lock of `context_chunk`,
-- `outbox_receipt` or `request_nonce` for the catalog change. All within the runner's `lock_timeout`. The two indexes
-- scan only the archive `context_object_removed` (the metadata of removed objects) under its SHARE lock: the trigger
-- finds an object and the newer checkpoints of its session by them instead of reading the whole archive per chunk.
-- They are built last, after the lock on `context_chunk`: a pruning delete of `context_object` locks `context_chunk`
-- (its cascade) before `context_object_removed` (its archive trigger), so the migration takes the two in the same
-- order and cannot deadlock with it. (The release stops the hub before `agent-hub migrate`; this matters only for a
-- run beside a live hub.)

DO $do$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM hub.schema_version v WHERE v.version = 20261214151831) THEN
    RAISE EXCEPTION 'narrow_archives requires 20261214151831_restore_archives to be applied first';
  END IF;
END
$do$;

DO $do$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a WHERE a.attrelid = 'hub.metric_rollup'::regclass
      AND a.attname = 'received_through' AND NOT a.attisdropped) THEN
    ALTER TABLE hub.metric_rollup ADD COLUMN received_through timestamptz NULL;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a WHERE a.attrelid = 'hub.metric_rollup_removed'::regclass
      AND a.attname = 'received_through' AND NOT a.attisdropped) THEN
    ALTER TABLE hub.metric_rollup_removed ADD COLUMN received_through timestamptz NULL;
  END IF;
END
$do$;

CREATE OR REPLACE FUNCTION hub.context_chunk_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM hub.context_object_removed r WHERE r.id = OLD.object_id AND r.kind = 'context'
      AND r.state = 'complete'
      AND NOT EXISTS (SELECT 1 FROM hub.context_object o WHERE o.id = r.id)
      AND (EXISTS (SELECT 1 FROM hub.context_object n WHERE n.task_id = r.task_id AND n.session_id = r.session_id
            AND n.kind = 'context' AND n.state = 'complete' AND n.id > r.id)
        OR EXISTS (SELECT 1 FROM hub.context_object_removed n WHERE n.session_id = r.session_id
            AND n.kind = 'context' AND n.state = 'complete' AND n.id > r.id))) THEN
    RETURN NULL;
  END IF;
  INSERT INTO hub.context_chunk_removed (object_id, chunk_index, ct, sha256)
    VALUES (OLD.object_id, OLD.chunk_index, OLD.ct, OLD.sha256);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.context_chunk_removed() FROM PUBLIC;

DO $do$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t WHERE t.tgrelid = 'hub.context_chunk'::regclass
      AND t.tgname = 'context_chunk_removed' AND t.tgdeferrable AND t.tginitdeferred) THEN
    DROP TRIGGER IF EXISTS context_chunk_removed ON hub.context_chunk;
    CREATE CONSTRAINT TRIGGER context_chunk_removed AFTER DELETE ON hub.context_chunk
      DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION hub.context_chunk_removed();
  END IF;
END
$do$;

CREATE OR REPLACE FUNCTION hub.metric_sample_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF (OLD.entity_kind <> 'workvm' OR OLD.state IS NULL OR OLD.state IN ('starting', 'running'))
      AND EXISTS (SELECT 1 FROM hub.metric_rollup r WHERE r.entity_kind = OLD.entity_kind
        AND r.entity_id = OLD.entity_id
        AND r.ts = pg_catalog.to_timestamp(pg_catalog.floor(EXTRACT(epoch FROM OLD.ts) / 300) * 300)
        AND OLD.received_at <= r.received_through) THEN
    RETURN NULL;
  END IF;
  INSERT INTO hub.metric_sample_removed (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, free_vm_slots, free_mem_bytes, received_at, session_id, cpus, guest_mem_total_bytes, guest_mem_available_bytes, mem_reserve_bytes, swap_total_bytes, mem_psi_some_avg10, mem_psi_some_avg60, mem_psi_full_avg10, mem_psi_full_avg60, oom_kills, mem_state, mem_alarms, cpu_busy_ratio, cpu_job_busy_ratio, cpu_psi_some_avg10, cpu_psi_some_total_usec, load1, cpu_probe)
    VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.cpu_ratio, OLD.mem_used_bytes, OLD.mem_limit_bytes, OLD.disk_used_bytes, OLD.disk_limit_bytes, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.free_vm_slots, OLD.free_mem_bytes, OLD.received_at, OLD.session_id, OLD.cpus, OLD.guest_mem_total_bytes, OLD.guest_mem_available_bytes, OLD.mem_reserve_bytes, OLD.swap_total_bytes, OLD.mem_psi_some_avg10, OLD.mem_psi_some_avg60, OLD.mem_psi_full_avg10, OLD.mem_psi_full_avg60, OLD.oom_kills, OLD.mem_state, OLD.mem_alarms, OLD.cpu_busy_ratio, OLD.cpu_job_busy_ratio, OLD.cpu_psi_some_avg10, OLD.cpu_psi_some_total_usec, OLD.load1, OLD.cpu_probe);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.metric_sample_removed() FROM PUBLIC;

CREATE OR REPLACE FUNCTION hub.metric_rollup_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.metric_rollup_removed (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, cpu_ratio_max, mem_used_bytes_avg, mem_used_bytes_max, mem_limit_bytes_avg, mem_limit_bytes_max, disk_used_bytes_avg, disk_used_bytes_max, disk_limit_bytes_avg, disk_limit_bytes_max, free_vm_slots_avg, free_vm_slots_max, free_mem_bytes_avg, free_mem_bytes_max, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, cpu_busy_ratio_avg, cpu_busy_ratio_max, cpu_job_busy_ratio_avg, cpu_job_busy_ratio_max, cpu_psi_some_avg10_avg, cpu_psi_some_avg10_max, load1_avg, load1_max, cpu_psi_some_total_usec, guest_mem_total_bytes_avg, guest_mem_total_bytes_max, guest_mem_available_bytes_avg, guest_mem_available_bytes_max, swap_total_bytes_avg, swap_total_bytes_max, mem_psi_some_avg10_avg, mem_psi_some_avg10_max, mem_psi_full_avg10_avg, mem_psi_full_avg10_max, mem_psi_some_avg60_avg, mem_psi_some_avg60_max, mem_psi_full_avg60_avg, mem_psi_full_avg60_max, oom_kills, received_through)
    VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.samples, OLD.cpu_ratio_avg, OLD.cpu_ratio_max, OLD.mem_used_bytes_avg, OLD.mem_used_bytes_max, OLD.mem_limit_bytes_avg, OLD.mem_limit_bytes_max, OLD.disk_used_bytes_avg, OLD.disk_used_bytes_max, OLD.disk_limit_bytes_avg, OLD.disk_limit_bytes_max, OLD.free_vm_slots_avg, OLD.free_vm_slots_max, OLD.free_mem_bytes_avg, OLD.free_mem_bytes_max, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.cpu_busy_ratio_avg, OLD.cpu_busy_ratio_max, OLD.cpu_job_busy_ratio_avg, OLD.cpu_job_busy_ratio_max, OLD.cpu_psi_some_avg10_avg, OLD.cpu_psi_some_avg10_max, OLD.load1_avg, OLD.load1_max, OLD.cpu_psi_some_total_usec, OLD.guest_mem_total_bytes_avg, OLD.guest_mem_total_bytes_max, OLD.guest_mem_available_bytes_avg, OLD.guest_mem_available_bytes_max, OLD.swap_total_bytes_avg, OLD.swap_total_bytes_max, OLD.mem_psi_some_avg10_avg, OLD.mem_psi_some_avg10_max, OLD.mem_psi_full_avg10_avg, OLD.mem_psi_full_avg10_max, OLD.mem_psi_some_avg60_avg, OLD.mem_psi_some_avg60_max, OLD.mem_psi_full_avg60_avg, OLD.mem_psi_full_avg60_max, OLD.oom_kills, OLD.received_through);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.metric_rollup_removed() FROM PUBLIC;

DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t WHERE t.tgrelid = 'hub.outbox_receipt'::regclass
      AND t.tgname = 'outbox_receipt_removed') THEN
    DROP TRIGGER outbox_receipt_removed ON hub.outbox_receipt;
  END IF;
  DROP FUNCTION IF EXISTS hub.outbox_receipt_removed();
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t WHERE t.tgrelid = 'hub.request_nonce'::regclass
      AND t.tgname = 'request_nonce_removed') THEN
    DROP TRIGGER request_nonce_removed ON hub.request_nonce;
  END IF;
  DROP FUNCTION IF EXISTS hub.request_nonce_removed();
END
$do$;

-- Last, after every lock on a live table (see Locks above): the SHARE lock of these two index builds on the archive
-- `context_object_removed` comes after the ACCESS EXCLUSIVE lock on `context_chunk`.
CREATE INDEX IF NOT EXISTS context_object_removed_id ON hub.context_object_removed (id);
CREATE INDEX IF NOT EXISTS context_object_removed_session ON hub.context_object_removed (session_id, id)
  WHERE kind = 'context' AND state = 'complete';
