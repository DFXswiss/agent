-- 20261215135608_audit_anchor: remove the legacy read rows of the audit with a signed anchor (owner decision of 2026-12-15, ADR-063 addendum)
-- requires: 0001_hub
--
-- The owner's decision of 2026-12-15 (ADR-063 addendum „Löschen mit neuem Ankerpunkt“): the audit rows
-- `read.device.pull`, `read.session.get_operation` and `read.session.get_subagent_result` from the time before the
-- fixes #1128 and #1019 are removed, and the hub then sets a signed anchor from which `agent-hub audit verify` proves
-- the chain without a gap again; before the anchor the chain is provable only up to the anchor.
--
-- This migration removes nothing. It adds the means, and `agent-hub audit prune-reads --apply`
-- (`agent_hub.audit.prune`) uses them once, by hand (runbook hub-storage section 9):
--
-- - `hub.audit_anchor` [AO]: the signed anchor, at most one row (`audit_anchor_one`). The writer may read it (the
--   verification of the hub and of `agent-hub audit verify`), only the owner writes it, nobody changes or removes it.
-- - `hub.prune_audit_reads(seqs)`: the function the removal uses. It runs with the owner's rights, refuses to run
--   once the anchor exists, and sets the transaction-local setting `hub.prune` to `audit.legacy_reads` for its own
--   DELETE only (and resets it).
-- - `hub.refuse_audit_change()`: the append-only guard of `hub.audit` alone. It refuses every change of a row of
--   `hub.audit` as `hub.refuse_change()` does, with the same message, and lets a DELETE through only when all three
--   hold: the transaction-local setting `hub.prune` is `audit.legacy_reads`; the row is one of
--   `read.session.get_operation` or `read.session.get_subagent_result` written before 2026-12-14T07:04:42Z (release
--   #1047, the first `main` with #1019) or of `read.device.pull` written before 2026-12-14T23:32:57Z (release #1152,
--   the first `main` with #1128) - the times of `agent_hub.audit.anchor.REMOVABLE`; and `hub.audit_anchor` holds no
--   row. Any other row named aborts the whole statement. The setting can be set by any session, so these conditions,
--   not the function, are what the database enforces: whoever deletes (the writer has no DELETE right on `hub.audit`;
--   the owner and a superuser do), no row of another action or a later time goes, and no row at all once the anchor
--   exists. The owner role owns the tables and could still switch a trigger off, as before this migration.
-- - The row trigger `audit_no_change` of `hub.audit` (migration 0001_hub) is created again on that function, enabled
--   always as before. `hub.refuse_change()` itself is not touched: every other append-only table, also `hub.event`
--   with its branches of 0051_storage_bounds, and the TRUNCATE trigger `audit_no_truncate` keep it, so another
--   migration that replaces `hub.refuse_change()` does not drop this guard, and this one drops none of its branches.
--
-- Locks: ACCESS EXCLUSIVE on `hub.audit` for the catalog change of its trigger only, inside the transaction of
-- `agent-hub migrate` while the hub is stopped; no row is read or rewritten.

CREATE FUNCTION hub.refuse_audit_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' AND current_setting('hub.prune', true) = 'audit.legacy_reads'
    AND ((OLD.action = 'read.device.pull' AND OLD.at < timestamptz '2026-12-14 23:32:57+00')
      OR (OLD.action IN ('read.session.get_operation', 'read.session.get_subagent_result')
        AND OLD.at < timestamptz '2026-12-14 07:04:42+00'))
    AND NOT EXISTS (SELECT 1 FROM hub.audit_anchor) THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'append-only rows are never changed or removed' USING ERRCODE = 'P0001';
END
$$;
REVOKE ALL ON FUNCTION hub.refuse_audit_change() FROM PUBLIC;

CREATE TABLE hub.audit_anchor (
  seq                  bigint      PRIMARY KEY CHECK (seq >= 1),
  hash                 text        NOT NULL CHECK (hash ~ '^[0-9a-f]{{64}}$'),
  kept                 bigint      NOT NULL CHECK (kept >= 1),
  kept_digest          text        NOT NULL CHECK (kept_digest ~ '^[0-9a-f]{{64}}$'),
  removed              bigint      NOT NULL CHECK (removed >= 1 AND kept + removed = seq),
  removed_first        bigint      NOT NULL CHECK (removed_first >= 1),
  removed_last         bigint      NOT NULL CHECK (removed_last >= removed_first AND removed_last < seq),
  session_reads_before timestamptz NOT NULL,
  device_reads_before  timestamptz NOT NULL,
  hub_key_id           text        NOT NULL CHECK (hub_key_id ~ '^[a-z0-9-]{{1,64}}$'),
  published_at         timestamptz NOT NULL CHECK (date_trunc('milliseconds', published_at) = published_at),
  signature            bytea       NOT NULL CHECK (octet_length(signature) = 64)
);
CREATE UNIQUE INDEX audit_anchor_one ON hub.audit_anchor ((true));

CREATE TRIGGER audit_anchor_no_change BEFORE UPDATE OR DELETE ON hub.audit_anchor
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER audit_anchor_no_truncate BEFORE TRUNCATE ON hub.audit_anchor
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.audit_anchor ENABLE ALWAYS TRIGGER audit_anchor_no_change;
ALTER TABLE hub.audit_anchor ENABLE ALWAYS TRIGGER audit_anchor_no_truncate;

REVOKE ALL ON hub.audit_anchor FROM PUBLIC;
GRANT SELECT ON hub.audit_anchor TO {writer};

CREATE FUNCTION hub.prune_audit_reads(p_seqs bigint[]) RETURNS bigint
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  removed bigint;
BEGIN
  IF EXISTS (SELECT 1 FROM hub.audit_anchor) THEN
    RAISE EXCEPTION 'the audit has its anchor: no row leaves it any more' USING ERRCODE = 'P0001';
  END IF;
  PERFORM set_config('hub.prune', 'audit.legacy_reads', true);
  DELETE FROM hub.audit a WHERE a.seq = ANY (p_seqs);
  GET DIAGNOSTICS removed = ROW_COUNT;
  PERFORM set_config('hub.prune', '', true);
  RETURN removed;
END
$$;
REVOKE ALL ON FUNCTION hub.prune_audit_reads(bigint[]) FROM PUBLIC;

-- The row guard of `hub.audit` moves to its own function, in this transaction, so the table is never unguarded.
DROP TRIGGER audit_no_change ON hub.audit;
CREATE TRIGGER audit_no_change BEFORE UPDATE OR DELETE ON hub.audit
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_audit_change();
ALTER TABLE hub.audit ENABLE ALWAYS TRIGGER audit_no_change;
