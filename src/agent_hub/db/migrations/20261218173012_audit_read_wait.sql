-- 20261218173012_audit_read_wait: The first rows of reads that wait for their place in the audit chain instead of waiting for the global audit lock (ADR-063 section 3 amendment of 2026-12-18, ADR-1191)
--
-- `hub.audit_read_wait` holds the prepared audit row of a read's first row of its read-log key while another
-- transaction holds the global audit lock (`agent_hub.audit.readwait`): the read's own transaction stores it and
-- commits before the read's answer leaves the hub, and the read log's sweeper appends it to `hub.audit` later, under
-- the lock, and sets `chained_seq` once. The columns are those of `hub.audit` without `seq` and the hash fields. The hub
-- never deletes a row (E-66) and changes only `chained_seq`, once: the writer has no DELETE grant. Additive: the
-- previous hub code neither reads nor writes the table.

CREATE TABLE hub.audit_read_wait (
  id            bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at            timestamptz NOT NULL,
  actor_id      uuid,
  actor_kind    text        NOT NULL,
  action        text        NOT NULL CHECK (action LIKE 'read.%'),
  result        text        NOT NULL,
  org_id        uuid,
  wg_id         uuid,
  task_id       uuid,
  session_id    uuid,
  device_id     uuid,
  target_kind   text,
  target_id     text,
  detail        jsonb       NOT NULL,
  event_id      uuid,
  agent_id      uuid,
  on_behalf_of  uuid,
  chained_seq   bigint      UNIQUE
);

-- the rows that still wait: the sweeper's check and its batch read (`readwait.chain`), and their count and oldest read
-- time in `GET /v1/orgs/{org}/audit/verify` (`readwait.status`), never the chained rows, which only grow
CREATE INDEX audit_read_wait_open ON hub.audit_read_wait (id) INCLUDE (at) WHERE chained_seq IS NULL;

-- a waiting row is the read's only record until it is chained: like `hub.audit` it is never removed, and only its
-- `chained_seq` is set, once, every other column unchanged (the guard of `hub.direct_message`, E-66)
CREATE FUNCTION hub.audit_read_wait_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP <> 'UPDATE' THEN
    RAISE EXCEPTION 'a waiting read row is never removed' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.chained_seq IS NOT NULL OR NEW.chained_seq IS NULL
     OR (to_jsonb(NEW) - 'chained_seq') IS DISTINCT FROM (to_jsonb(OLD) - 'chained_seq') THEN
    RAISE EXCEPTION 'only the chain place of a waiting read row is set, once' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION hub.audit_read_wait_kept() FROM PUBLIC;
CREATE TRIGGER audit_read_wait_kept BEFORE UPDATE OR DELETE ON hub.audit_read_wait
  FOR EACH ROW EXECUTE FUNCTION hub.audit_read_wait_kept();
CREATE TRIGGER audit_read_wait_no_truncate BEFORE TRUNCATE ON hub.audit_read_wait
  FOR EACH STATEMENT EXECUTE FUNCTION hub.audit_read_wait_kept();
ALTER TABLE hub.audit_read_wait ENABLE ALWAYS TRIGGER audit_read_wait_kept;
ALTER TABLE hub.audit_read_wait ENABLE ALWAYS TRIGGER audit_read_wait_no_truncate;

REVOKE ALL ON hub.audit_read_wait FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.audit_read_wait TO {writer};
