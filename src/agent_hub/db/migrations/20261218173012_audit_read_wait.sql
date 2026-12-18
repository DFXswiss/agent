-- 20261218173012_audit_read_wait: The first rows of reads that wait for their place in the audit chain instead of waiting for the global audit lock (ADR-063 section 3 amendment of 2026-12-18, ADR-1191)
--
-- `hub.audit_read_wait` holds the prepared audit row of a read's first row of its read-log key while another
-- transaction holds the global audit lock (`agent_hub.audit.readwait`): the read's own transaction stores it and
-- commits before the read's answer leaves the hub, and the read log's sweeper appends it to `hub.audit` later, under
-- the lock and sets `chained_seq` once. The columns are those of `hub.audit` without `seq` and the hash fields. A row
-- whose form the chain no longer accepts gets `refused_at` once instead and stays here, logged. The hub never deletes
-- a row (E-66) and changes only `chained_seq` or `refused_at`, once: the writer has no DELETE grant. Additive: the previous hub code neither reads nor writes the table.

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
  chained_seq   bigint      UNIQUE,
  refused_at    timestamptz,
  CHECK (chained_seq IS NULL OR refused_at IS NULL)
);

-- the rows that still wait: the sweeper's check and its batch read (`readwait.chain`); a row the chain refuses (its
-- form no longer passes `validate_row`) gets `refused_at` once and leaves this index, so it never holds up the others
CREATE INDEX audit_read_wait_open ON hub.audit_read_wait (id) WHERE chained_seq IS NULL AND refused_at IS NULL;
-- the rows the chain refused: their count in `GET /v1/orgs/{org}/audit/verify` (`readwait.status`) reads this small
-- index alone, never the chained rows, which only grow
CREATE INDEX audit_read_wait_refused ON hub.audit_read_wait (id) WHERE refused_at IS NOT NULL;

REVOKE ALL ON hub.audit_read_wait FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.audit_read_wait TO {writer};
