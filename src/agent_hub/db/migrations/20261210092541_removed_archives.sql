-- 20261210092541_removed_archives: the rows the retention of the bulk tables removes move to an archive (rule E-66 of KONZEPT:
-- the hub does not delete; pattern A of `agent_hub.storage.history`).
-- requires: 20261210092540_row_history
-- requires: 20261210090918_cpu_health
--
-- The checkpoints and logs (`context_object`, `context_chunk`), the attachments (`attachment_object`,
-- `attachment_chunk`), the outbox receipts (`outbox_receipt`), the monitoring series (`metric_sample`,
-- `metric_rollup`) and the request nonces of the signature gate (`request_nonce`: one per signed request, kept only
-- for the replay window in the live table) keep their retention jobs: what readers load stays bounded (ADR-111). A
-- replay check reads only the live table, so a moved nonce is never accepted or refused anew. Each deleted row - by a
-- job,
-- by the commit of a newer checkpoint, by the previous hub code during a rollout, or by `ON DELETE CASCADE` from its
-- object or task - is copied by an AFTER DELETE trigger into `hub.<table>_removed`: the live columns with the same
-- names and types, every one nullable, no foreign key and no check (a row is kept as it was, whatever later rules
-- say), plus `removed_seq` (the order of removal) and `removed_at`. No reader reads an archive: a removed checkpoint
-- stays `context_missing` for a session, a removed attachment unavailable, exactly as before.
--
-- The trigger functions run with the owner's rights (SECURITY DEFINER, fixed search_path); the writer holds only
-- SELECT on an archive. Every archive is append-only like `hub.event` (`hub.refuse_change()`, also for the owner and
-- under `session_replication_role = replica`). The index of each archive is its export key (org, object or device:
-- `agent_hub.backup.tables`).
--
-- The previous hub code runs on this schema unchanged; its deletes move the rows the same way.

-- The owner of a request nonce, for the export (`agent_hub.backup.tables`): a key ID names a device (`device.<id>`),
-- an agent (`agent.<id>`: its user, else the session of an orchestrator pairing) or a browser session
-- (`session.<...>`: its user); the platform root belongs to the whole hub. `hub.nonce_owner()` resolves it from the
-- live rows, else from the kept delete rows of `hub.row_history`; a key whose owner is unknown (an anonymous pairing)
-- and any key of none of these forms (a `device.` key without 32 hex digits) is `none`: kept, in no export. Key IDs are compared in lower case (the gate accepts only lower case anyway,
-- `agent_hub.auth.keys.KEY_ID_RE`). The BEFORE INSERT trigger `request_nonce_owner` stores the owner with every
-- nonce, also one of the previous hub code, while the key's owner certainly exists. No reader of the replay check
-- reads the two columns. The nonces stored before this migration get their owner here.

ALTER TABLE hub.request_nonce ADD COLUMN owner_kind text NULL
  CHECK (owner_kind IN ('device', 'user', 'session', 'hub', 'none'));
ALTER TABLE hub.request_nonce ADD COLUMN owner_id uuid NULL;

CREATE FUNCTION hub.nonce_owner(p_key text, OUT kind text, OUT owner uuid)
  LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  lowered text := lower(p_key);
  prefix  text := split_part(lower(p_key), '.', 1);
  rest    text := substr(lower(p_key), length(split_part(p_key, '.', 1)) + 2);
BEGIN
  -- the platform root is the hub's; any key that is not one of the hub's known forms belongs to no owner
  kind := CASE WHEN lowered = 'platform-root' THEN 'hub' ELSE 'none' END;
  owner := NULL;
  IF prefix = 'device' AND rest ~ '^[0-9a-f]{{32}}$' THEN
    kind := 'device';
    owner := rest::uuid;
  ELSIF prefix = 'agent' THEN
    kind := 'none';
    IF rest ~ '^[0-9a-f]{{32}}$' THEN
      SELECT CASE WHEN a.user_id IS NULL THEN 'session' ELSE 'user' END, COALESCE(a.user_id, a.session_id)
        INTO kind, owner FROM hub.agent a WHERE a.id = rest::uuid;
      IF NOT FOUND THEN
        SELECT CASE WHEN h.old_values ->> 'user_id' IS NULL THEN 'session' ELSE 'user' END,
            COALESCE(h.old_values ->> 'user_id', h.old_values ->> 'session_id')::uuid
          INTO kind, owner FROM hub.row_history h
          WHERE h.table_name = 'agent' AND h.op = 'delete' AND h.row_key ->> 'id' = rest::uuid::text
          ORDER BY h.changed_at DESC LIMIT 1;
      END IF;
    END IF;
  ELSIF prefix = 'session' THEN
    kind := 'user';
    SELECT s.user_id INTO owner FROM hub.browser_session s WHERE s.key_id = lowered;
    IF owner IS NULL THEN
      SELECT (h.old_values ->> 'user_id')::uuid INTO owner FROM hub.row_history h
        WHERE h.table_name = 'browser_session' AND h.op = 'delete' AND h.row_key ->> 'key_id' = lowered
        ORDER BY h.changed_at DESC LIMIT 1;
    END IF;
  END IF;
  IF kind IS NULL OR (kind <> 'hub' AND owner IS NULL) THEN
    kind := 'none';
    owner := NULL;
  END IF;
END
$$;
REVOKE ALL ON FUNCTION hub.nonce_owner(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.nonce_owner(text) TO {writer};

CREATE FUNCTION hub.request_nonce_owner() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF NEW.owner_kind IS NULL THEN
    SELECT o.kind, o.owner INTO NEW.owner_kind, NEW.owner_id FROM hub.nonce_owner(NEW.key_id) o;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.request_nonce_owner() FROM PUBLIC;
CREATE TRIGGER request_nonce_owner BEFORE INSERT ON hub.request_nonce
  FOR EACH ROW EXECUTE FUNCTION hub.request_nonce_owner();

UPDATE hub.request_nonce n SET (owner_kind, owner_id) = (SELECT o.kind, o.owner FROM hub.nonce_owner(n.key_id) o);

CREATE TABLE hub.context_object_removed (
  removed_seq   bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at    timestamptz NOT NULL DEFAULT now(),
  id            uuid        NULL,
  org_id        uuid        NULL,
  wg_id         uuid        NULL,
  task_id       uuid        NULL,
  session_id    uuid        NULL,
  author_id     uuid        NULL,
  state         text        NULL,
  chunks        integer     NULL,
  size          bigint      NULL,
  epoch         integer     NULL,
  digest        text        NULL,
  manifest_text text        NULL,
  sig           bytea       NULL,
  created_at    timestamptz NULL,
  updated_at    timestamptz NULL,
  completed_at  timestamptz NULL,
  kind          text        NULL,
  released_at   timestamptz NULL
);
CREATE INDEX context_object_removed_export ON hub.context_object_removed (org_id);
CREATE FUNCTION hub.context_object_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.context_object_removed (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, epoch, digest, manifest_text, sig, created_at, updated_at, completed_at, kind, released_at)
    VALUES (OLD.id, OLD.org_id, OLD.wg_id, OLD.task_id, OLD.session_id, OLD.author_id, OLD.state, OLD.chunks, OLD.size, OLD.epoch, OLD.digest, OLD.manifest_text, OLD.sig, OLD.created_at, OLD.updated_at, OLD.completed_at, OLD.kind, OLD.released_at);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.context_object_removed() FROM PUBLIC;
CREATE TRIGGER context_object_removed AFTER DELETE ON hub.context_object
  FOR EACH ROW EXECUTE FUNCTION hub.context_object_removed();
CREATE TRIGGER context_object_removed_no_change BEFORE UPDATE OR DELETE ON hub.context_object_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER context_object_removed_no_truncate BEFORE TRUNCATE ON hub.context_object_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.context_object_removed ENABLE ALWAYS TRIGGER context_object_removed_no_change;
ALTER TABLE hub.context_object_removed ENABLE ALWAYS TRIGGER context_object_removed_no_truncate;
REVOKE ALL ON hub.context_object_removed FROM PUBLIC;
GRANT SELECT ON hub.context_object_removed TO {writer};

CREATE TABLE hub.context_chunk_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  object_id   uuid        NULL,
  chunk_index integer     NULL,
  ct          bytea       NULL,
  sha256      bytea       NULL
);
CREATE INDEX context_chunk_removed_export ON hub.context_chunk_removed (object_id);
CREATE FUNCTION hub.context_chunk_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.context_chunk_removed (object_id, chunk_index, ct, sha256)
    VALUES (OLD.object_id, OLD.chunk_index, OLD.ct, OLD.sha256);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.context_chunk_removed() FROM PUBLIC;
CREATE TRIGGER context_chunk_removed AFTER DELETE ON hub.context_chunk
  FOR EACH ROW EXECUTE FUNCTION hub.context_chunk_removed();
CREATE TRIGGER context_chunk_removed_no_change BEFORE UPDATE OR DELETE ON hub.context_chunk_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER context_chunk_removed_no_truncate BEFORE TRUNCATE ON hub.context_chunk_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_change;
ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_truncate;
REVOKE ALL ON hub.context_chunk_removed FROM PUBLIC;
GRANT SELECT ON hub.context_chunk_removed TO {writer};

CREATE TABLE hub.attachment_object_removed (
  removed_seq  bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at   timestamptz NOT NULL DEFAULT now(),
  id           uuid        NULL,
  org_id       uuid        NULL,
  wg_id        uuid        NULL,
  author_id    uuid        NULL,
  state        text        NULL,
  chunks       integer     NULL,
  size         bigint      NULL,
  digest       text        NULL,
  created_at   timestamptz NULL,
  updated_at   timestamptz NULL,
  completed_at timestamptz NULL
);
CREATE INDEX attachment_object_removed_export ON hub.attachment_object_removed (org_id);
CREATE FUNCTION hub.attachment_object_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.attachment_object_removed (id, org_id, wg_id, author_id, state, chunks, size, digest, created_at, updated_at, completed_at)
    VALUES (OLD.id, OLD.org_id, OLD.wg_id, OLD.author_id, OLD.state, OLD.chunks, OLD.size, OLD.digest, OLD.created_at, OLD.updated_at, OLD.completed_at);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.attachment_object_removed() FROM PUBLIC;
CREATE TRIGGER attachment_object_removed AFTER DELETE ON hub.attachment_object
  FOR EACH ROW EXECUTE FUNCTION hub.attachment_object_removed();
CREATE TRIGGER attachment_object_removed_no_change BEFORE UPDATE OR DELETE ON hub.attachment_object_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER attachment_object_removed_no_truncate BEFORE TRUNCATE ON hub.attachment_object_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.attachment_object_removed ENABLE ALWAYS TRIGGER attachment_object_removed_no_change;
ALTER TABLE hub.attachment_object_removed ENABLE ALWAYS TRIGGER attachment_object_removed_no_truncate;
REVOKE ALL ON hub.attachment_object_removed FROM PUBLIC;
GRANT SELECT ON hub.attachment_object_removed TO {writer};

CREATE TABLE hub.attachment_chunk_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  object_id   uuid        NULL,
  chunk_index integer     NULL,
  ct          bytea       NULL,
  sha256      bytea       NULL
);
CREATE INDEX attachment_chunk_removed_export ON hub.attachment_chunk_removed (object_id);
CREATE FUNCTION hub.attachment_chunk_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.attachment_chunk_removed (object_id, chunk_index, ct, sha256)
    VALUES (OLD.object_id, OLD.chunk_index, OLD.ct, OLD.sha256);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.attachment_chunk_removed() FROM PUBLIC;
CREATE TRIGGER attachment_chunk_removed AFTER DELETE ON hub.attachment_chunk
  FOR EACH ROW EXECUTE FUNCTION hub.attachment_chunk_removed();
CREATE TRIGGER attachment_chunk_removed_no_change BEFORE UPDATE OR DELETE ON hub.attachment_chunk_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER attachment_chunk_removed_no_truncate BEFORE TRUNCATE ON hub.attachment_chunk_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.attachment_chunk_removed ENABLE ALWAYS TRIGGER attachment_chunk_removed_no_change;
ALTER TABLE hub.attachment_chunk_removed ENABLE ALWAYS TRIGGER attachment_chunk_removed_no_truncate;
REVOKE ALL ON hub.attachment_chunk_removed FROM PUBLIC;
GRANT SELECT ON hub.attachment_chunk_removed TO {writer};

CREATE TABLE hub.outbox_receipt_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  device_id   uuid        NULL,
  origin_seq  bigint      NULL,
  item_kind   text        NULL,
  item_sha256 bytea       NULL,
  status      text        NULL,
  error       text        NULL,
  received_at timestamptz NULL
);
CREATE INDEX outbox_receipt_removed_export ON hub.outbox_receipt_removed (device_id);
CREATE FUNCTION hub.outbox_receipt_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.outbox_receipt_removed (device_id, origin_seq, item_kind, item_sha256, status, error, received_at)
    VALUES (OLD.device_id, OLD.origin_seq, OLD.item_kind, OLD.item_sha256, OLD.status, OLD.error, OLD.received_at);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.outbox_receipt_removed() FROM PUBLIC;
CREATE TRIGGER outbox_receipt_removed AFTER DELETE ON hub.outbox_receipt
  FOR EACH ROW EXECUTE FUNCTION hub.outbox_receipt_removed();
CREATE TRIGGER outbox_receipt_removed_no_change BEFORE UPDATE OR DELETE ON hub.outbox_receipt_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER outbox_receipt_removed_no_truncate BEFORE TRUNCATE ON hub.outbox_receipt_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.outbox_receipt_removed ENABLE ALWAYS TRIGGER outbox_receipt_removed_no_change;
ALTER TABLE hub.outbox_receipt_removed ENABLE ALWAYS TRIGGER outbox_receipt_removed_no_truncate;
REVOKE ALL ON hub.outbox_receipt_removed FROM PUBLIC;
GRANT SELECT ON hub.outbox_receipt_removed TO {writer};

CREATE TABLE hub.metric_sample_removed (
  removed_seq               bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at                timestamptz NOT NULL DEFAULT now(),
  entity_kind               text        NULL,
  entity_id                 text        NULL,
  ts                        timestamptz NULL,
  device_id                 uuid        NULL,
  cpu_ratio                 real        NULL,
  mem_used_bytes            bigint      NULL,
  mem_limit_bytes           bigint      NULL,
  disk_used_bytes           bigint      NULL,
  disk_limit_bytes          bigint      NULL,
  net_rx_bytes              bigint      NULL,
  net_tx_bytes              bigint      NULL,
  uptime_seconds            bigint      NULL,
  reachable                 boolean     NULL,
  state                     text        NULL,
  free_vm_slots             integer     NULL,
  free_mem_bytes            bigint      NULL,
  received_at               timestamptz NULL,
  session_id                uuid        NULL,
  cpus                      smallint    NULL,
  guest_mem_total_bytes     bigint      NULL,
  guest_mem_available_bytes bigint      NULL,
  mem_reserve_bytes         bigint      NULL,
  swap_total_bytes          bigint      NULL,
  mem_psi_some_avg10        real        NULL,
  mem_psi_some_avg60        real        NULL,
  mem_psi_full_avg10        real        NULL,
  mem_psi_full_avg60        real        NULL,
  oom_kills                 bigint      NULL,
  mem_state                 text        NULL,
  mem_alarms                text[]      NULL,
  cpu_busy_ratio            real        NULL,
  cpu_job_busy_ratio        real        NULL,
  cpu_psi_some_avg10        real        NULL,
  cpu_psi_some_total_usec   bigint      NULL,
  load1                     real        NULL,
  cpu_probe                 text        NULL
);
CREATE INDEX metric_sample_removed_export ON hub.metric_sample_removed (device_id);
CREATE FUNCTION hub.metric_sample_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.metric_sample_removed (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, free_vm_slots, free_mem_bytes, received_at, session_id, cpus, guest_mem_total_bytes, guest_mem_available_bytes, mem_reserve_bytes, swap_total_bytes, mem_psi_some_avg10, mem_psi_some_avg60, mem_psi_full_avg10, mem_psi_full_avg60, oom_kills, mem_state, mem_alarms, cpu_busy_ratio, cpu_job_busy_ratio, cpu_psi_some_avg10, cpu_psi_some_total_usec, load1, cpu_probe)
    VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.cpu_ratio, OLD.mem_used_bytes, OLD.mem_limit_bytes, OLD.disk_used_bytes, OLD.disk_limit_bytes, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.free_vm_slots, OLD.free_mem_bytes, OLD.received_at, OLD.session_id, OLD.cpus, OLD.guest_mem_total_bytes, OLD.guest_mem_available_bytes, OLD.mem_reserve_bytes, OLD.swap_total_bytes, OLD.mem_psi_some_avg10, OLD.mem_psi_some_avg60, OLD.mem_psi_full_avg10, OLD.mem_psi_full_avg60, OLD.oom_kills, OLD.mem_state, OLD.mem_alarms, OLD.cpu_busy_ratio, OLD.cpu_job_busy_ratio, OLD.cpu_psi_some_avg10, OLD.cpu_psi_some_total_usec, OLD.load1, OLD.cpu_probe);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.metric_sample_removed() FROM PUBLIC;
CREATE TRIGGER metric_sample_removed AFTER DELETE ON hub.metric_sample
  FOR EACH ROW EXECUTE FUNCTION hub.metric_sample_removed();
CREATE TRIGGER metric_sample_removed_no_change BEFORE UPDATE OR DELETE ON hub.metric_sample_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER metric_sample_removed_no_truncate BEFORE TRUNCATE ON hub.metric_sample_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.metric_sample_removed ENABLE ALWAYS TRIGGER metric_sample_removed_no_change;
ALTER TABLE hub.metric_sample_removed ENABLE ALWAYS TRIGGER metric_sample_removed_no_truncate;
REVOKE ALL ON hub.metric_sample_removed FROM PUBLIC;
GRANT SELECT ON hub.metric_sample_removed TO {writer};

CREATE TABLE hub.metric_rollup_removed (
  removed_seq                   bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at                    timestamptz NOT NULL DEFAULT now(),
  entity_kind                   text        NULL,
  entity_id                     text        NULL,
  ts                            timestamptz NULL,
  device_id                     uuid        NULL,
  samples                       integer     NULL,
  cpu_ratio_avg                 real        NULL,
  cpu_ratio_max                 real        NULL,
  mem_used_bytes_avg            bigint      NULL,
  mem_used_bytes_max            bigint      NULL,
  mem_limit_bytes_avg           bigint      NULL,
  mem_limit_bytes_max           bigint      NULL,
  disk_used_bytes_avg           bigint      NULL,
  disk_used_bytes_max           bigint      NULL,
  disk_limit_bytes_avg          bigint      NULL,
  disk_limit_bytes_max          bigint      NULL,
  free_vm_slots_avg             real        NULL,
  free_vm_slots_max             integer     NULL,
  free_mem_bytes_avg            bigint      NULL,
  free_mem_bytes_max            bigint      NULL,
  net_rx_bytes                  bigint      NULL,
  net_tx_bytes                  bigint      NULL,
  uptime_seconds                bigint      NULL,
  reachable                     boolean     NULL,
  state                         text        NULL,
  cpu_busy_ratio_avg            real        NULL,
  cpu_busy_ratio_max            real        NULL,
  cpu_job_busy_ratio_avg        real        NULL,
  cpu_job_busy_ratio_max        real        NULL,
  cpu_psi_some_avg10_avg        real        NULL,
  cpu_psi_some_avg10_max        real        NULL,
  load1_avg                     real        NULL,
  load1_max                     real        NULL,
  cpu_psi_some_total_usec       bigint      NULL,
  guest_mem_total_bytes_avg     bigint      NULL,
  guest_mem_total_bytes_max     bigint      NULL,
  guest_mem_available_bytes_avg bigint      NULL,
  guest_mem_available_bytes_max bigint      NULL,
  swap_total_bytes_avg          bigint      NULL,
  swap_total_bytes_max          bigint      NULL,
  mem_psi_some_avg10_avg        real        NULL,
  mem_psi_some_avg10_max        real        NULL,
  mem_psi_full_avg10_avg        real        NULL,
  mem_psi_full_avg10_max        real        NULL,
  mem_psi_some_avg60_avg        real        NULL,
  mem_psi_some_avg60_max        real        NULL,
  mem_psi_full_avg60_avg        real        NULL,
  mem_psi_full_avg60_max        real        NULL,
  oom_kills                     bigint      NULL
);
CREATE INDEX metric_rollup_removed_export ON hub.metric_rollup_removed (device_id);
CREATE FUNCTION hub.metric_rollup_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.metric_rollup_removed (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, cpu_ratio_max, mem_used_bytes_avg, mem_used_bytes_max, mem_limit_bytes_avg, mem_limit_bytes_max, disk_used_bytes_avg, disk_used_bytes_max, disk_limit_bytes_avg, disk_limit_bytes_max, free_vm_slots_avg, free_vm_slots_max, free_mem_bytes_avg, free_mem_bytes_max, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, cpu_busy_ratio_avg, cpu_busy_ratio_max, cpu_job_busy_ratio_avg, cpu_job_busy_ratio_max, cpu_psi_some_avg10_avg, cpu_psi_some_avg10_max, load1_avg, load1_max, cpu_psi_some_total_usec, guest_mem_total_bytes_avg, guest_mem_total_bytes_max, guest_mem_available_bytes_avg, guest_mem_available_bytes_max, swap_total_bytes_avg, swap_total_bytes_max, mem_psi_some_avg10_avg, mem_psi_some_avg10_max, mem_psi_full_avg10_avg, mem_psi_full_avg10_max, mem_psi_some_avg60_avg, mem_psi_some_avg60_max, mem_psi_full_avg60_avg, mem_psi_full_avg60_max, oom_kills)
    VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.samples, OLD.cpu_ratio_avg, OLD.cpu_ratio_max, OLD.mem_used_bytes_avg, OLD.mem_used_bytes_max, OLD.mem_limit_bytes_avg, OLD.mem_limit_bytes_max, OLD.disk_used_bytes_avg, OLD.disk_used_bytes_max, OLD.disk_limit_bytes_avg, OLD.disk_limit_bytes_max, OLD.free_vm_slots_avg, OLD.free_vm_slots_max, OLD.free_mem_bytes_avg, OLD.free_mem_bytes_max, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.cpu_busy_ratio_avg, OLD.cpu_busy_ratio_max, OLD.cpu_job_busy_ratio_avg, OLD.cpu_job_busy_ratio_max, OLD.cpu_psi_some_avg10_avg, OLD.cpu_psi_some_avg10_max, OLD.load1_avg, OLD.load1_max, OLD.cpu_psi_some_total_usec, OLD.guest_mem_total_bytes_avg, OLD.guest_mem_total_bytes_max, OLD.guest_mem_available_bytes_avg, OLD.guest_mem_available_bytes_max, OLD.swap_total_bytes_avg, OLD.swap_total_bytes_max, OLD.mem_psi_some_avg10_avg, OLD.mem_psi_some_avg10_max, OLD.mem_psi_full_avg10_avg, OLD.mem_psi_full_avg10_max, OLD.mem_psi_some_avg60_avg, OLD.mem_psi_some_avg60_max, OLD.mem_psi_full_avg60_avg, OLD.mem_psi_full_avg60_max, OLD.oom_kills);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.metric_rollup_removed() FROM PUBLIC;
CREATE TRIGGER metric_rollup_removed AFTER DELETE ON hub.metric_rollup
  FOR EACH ROW EXECUTE FUNCTION hub.metric_rollup_removed();
CREATE TRIGGER metric_rollup_removed_no_change BEFORE UPDATE OR DELETE ON hub.metric_rollup_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER metric_rollup_removed_no_truncate BEFORE TRUNCATE ON hub.metric_rollup_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.metric_rollup_removed ENABLE ALWAYS TRIGGER metric_rollup_removed_no_change;
ALTER TABLE hub.metric_rollup_removed ENABLE ALWAYS TRIGGER metric_rollup_removed_no_truncate;
REVOKE ALL ON hub.metric_rollup_removed FROM PUBLIC;
GRANT SELECT ON hub.metric_rollup_removed TO {writer};

CREATE TABLE hub.request_nonce_removed (
  removed_seq bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  removed_at  timestamptz NOT NULL DEFAULT now(),
  key_id      text        NULL,
  nonce       text        NULL,
  seen_at     timestamptz NULL,
  owner_kind  text        NULL,
  owner_id    uuid        NULL
);
CREATE INDEX request_nonce_removed_export ON hub.request_nonce_removed (owner_kind, owner_id);
CREATE FUNCTION hub.request_nonce_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.request_nonce_removed (key_id, nonce, seen_at, owner_kind, owner_id)
    VALUES (OLD.key_id, OLD.nonce, OLD.seen_at, OLD.owner_kind, OLD.owner_id);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.request_nonce_removed() FROM PUBLIC;
CREATE TRIGGER request_nonce_removed AFTER DELETE ON hub.request_nonce
  FOR EACH ROW EXECUTE FUNCTION hub.request_nonce_removed();
CREATE TRIGGER request_nonce_removed_no_change BEFORE UPDATE OR DELETE ON hub.request_nonce_removed
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER request_nonce_removed_no_truncate BEFORE TRUNCATE ON hub.request_nonce_removed
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.request_nonce_removed ENABLE ALWAYS TRIGGER request_nonce_removed_no_change;
ALTER TABLE hub.request_nonce_removed ENABLE ALWAYS TRIGGER request_nonce_removed_no_truncate;
REVOKE ALL ON hub.request_nonce_removed FROM PUBLIC;
GRANT SELECT ON hub.request_nonce_removed TO {writer};
