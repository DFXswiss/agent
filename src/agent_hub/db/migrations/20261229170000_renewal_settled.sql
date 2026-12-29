-- 20261229170000_renewal_settled: a new copy of a renewal and its end never miss each other (ADR-538)
-- requires: 20261229133000_renewal_reopened_at
-- requires: 20261229090300_renewal_proof
-- requires: 20261210092540_row_history
--
-- ADR-538 section 7 step P2, 02-data-model.md section 2.7. `renewal_handover_reopened` of
-- 20261229133000_renewal_reopened_at locks a stored copy before it decides about a new one. Three gaps were left:
--
-- 1. Two first hand-overs for different executors at once find no copy to lock. One is confirmed before the other
--    commits, and the other one stays open after the end of the renewal.
-- 2. The hub code of before confirms with one statement. It waits for the lock of the new copy, but its snapshot is
--    older than that copy, so it does not end it.
-- 3. A copy without a generation, of an older runner, was not looked at: a confirmation between the check of the hub
--    code and its insert left it open, although the ID was never used again.
--
-- An executor could take such an open copy and write a renewal that is settled.
--
-- The database now serialises both by a lock of the transaction on the sender, the record and the replaced version:
--
-- - `renewal_handover_reopened` (BEFORE INSERT) takes it and then looks for the end of the renewal, in a statement of
--   its own, which sees everything committed before the lock was given. It locks no row.
-- - `renewal_handover_settled` (AFTER UPDATE) takes it after an update that ends a renewal (`written`, `gone`,
--   `superseded`), and then ends in the same way every open copy that update did not see.
--
-- So whichever comes first, the other one sees it, whichever hub code asks. One order of the locks holds for all: the
-- rows of a renewal first, then this lock. The hub code therefore waits for no row once it stored a copy
-- (`renewals._name_kind`), and its confirmations of one renewal run one after the other (`renewals._SETTLING`).
--
-- A copy without a generation belongs to a renewal that ended only while no record of its ID was removed: later nobody
-- can tell which login it means, so it is stored, and stays open, as before.
--
-- A restore (`agent_hub.restoring`) writes the rows as exported: an open copy beside the end of its renewal is one
-- without a generation whose ID was removed, or one a gap left in a backup of before, and no row is left out.
--
-- The rows there are: an open copy of a renewal that ended, left by one of the gaps, gets the end of its sibling;
-- `hub.row_history` keeps what it held (rule E-66). Each CREATE TRIGGER holds the table against writers until the end, so
-- no copy and no confirmation comes in between; the rows are locked in the order of their ID.

CREATE OR REPLACE FUNCTION hub.renewal_handover_reopened() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  former record;
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NEW;
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(
    'renewal_handover:' || NEW.device_id || ':' || NEW.subscription_id || ':' || NEW.base_version, 0));
  PERFORM 1 FROM hub.renewal_handover h
   WHERE h.device_id = NEW.device_id AND h.subscription_id = NEW.subscription_id
     AND h.base_version = NEW.base_version AND h.generation IS NOT DISTINCT FROM NEW.generation
     AND NOT h.reopened AND h.outcome <> 'refused'
   LIMIT 1;
  IF FOUND AND (NEW.generation IS NOT NULL OR NOT EXISTS (SELECT 1 FROM hub.row_history d
      WHERE d.table_name = 'credential' AND d.op = 'delete' AND d.row_key ->> 'id' = NEW.subscription_id::text)) THEN
    RETURN NULL;
  END IF;
  SELECT h.confirmed_at, h.confirmed_by, h.outcome, h.reopened_at INTO former FROM hub.renewal_handover h
   WHERE h.device_id = NEW.device_id AND h.subscription_id = NEW.subscription_id
     AND h.base_version = NEW.base_version AND h.generation = NEW.generation
     AND h.reopened_at IS NOT NULL AND h.confirmed_at IS NOT NULL
   ORDER BY NOT h.reopened, h.id LIMIT 1;
  IF FOUND THEN
    NEW.confirmed_at := former.confirmed_at;
    NEW.confirmed_by := former.confirmed_by;
    NEW.outcome := former.outcome;
    NEW.confirmed_generation := NEW.generation;
    NEW.reopened := true;
    NEW.reopened_at := former.reopened_at;
  END IF;
  RETURN NEW;
END
$$;
-- its condition left out a copy without a generation (20261229123000_renewal_reopened)
CREATE OR REPLACE TRIGGER renewal_handover_reopened BEFORE INSERT ON hub.renewal_handover
  FOR EACH ROW WHEN (NEW.confirmed_at IS NULL)
  EXECUTE FUNCTION hub.renewal_handover_reopened();

CREATE FUNCTION hub.renewal_handover_settled() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended(
    'renewal_handover:' || NEW.device_id || ':' || NEW.subscription_id || ':' || NEW.base_version, 0));
  IF NEW.generation IS NULL AND EXISTS (SELECT 1 FROM hub.row_history d
      WHERE d.table_name = 'credential' AND d.op = 'delete' AND d.row_key ->> 'id' = NEW.subscription_id::text) THEN
    RETURN NULL;
  END IF;
  WITH late AS (
    SELECT h.id FROM hub.renewal_handover h
     WHERE h.device_id = NEW.device_id AND h.subscription_id = NEW.subscription_id
       AND h.base_version = NEW.base_version AND h.generation IS NOT DISTINCT FROM NEW.generation
       AND (h.confirmed_at IS NULL OR h.reopened)
     ORDER BY h.id
       FOR UPDATE
  )
  UPDATE hub.renewal_handover h
     SET confirmed_at = NEW.confirmed_at, confirmed_by = NEW.confirmed_by, outcome = NEW.outcome,
         confirmed_generation = NEW.generation, reopened = false
    FROM late WHERE h.id = late.id;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.renewal_handover_settled() FROM PUBLIC;
CREATE TRIGGER renewal_handover_settled AFTER UPDATE ON hub.renewal_handover
  FOR EACH ROW
  WHEN ((OLD.confirmed_at IS NULL OR OLD.reopened)
    AND NEW.confirmed_at IS NOT NULL AND NOT NEW.reopened AND NEW.outcome <> 'refused')
  EXECUTE FUNCTION hub.renewal_handover_settled();

WITH late AS (
  SELECT h.id, h.generation, h.confirmed_at AS old_at, h.confirmed_by AS old_by, h.outcome AS old_outcome,
      h.confirmed_generation AS old_generation, h.reopened AS old_reopened, e.confirmed_at, e.confirmed_by, e.outcome
    FROM hub.renewal_handover h
    JOIN LATERAL (SELECT s.confirmed_at, s.confirmed_by, s.outcome FROM hub.renewal_handover s
      WHERE s.device_id = h.device_id AND s.subscription_id = h.subscription_id AND s.base_version = h.base_version
        AND s.generation IS NOT DISTINCT FROM h.generation AND NOT s.reopened AND s.outcome <> 'refused'
      ORDER BY s.confirmed_at, s.id LIMIT 1) e ON true
   WHERE (h.confirmed_at IS NULL OR h.reopened)
     AND (h.generation IS NOT NULL OR NOT EXISTS (SELECT 1 FROM hub.row_history d
       WHERE d.table_name = 'credential' AND d.op = 'delete' AND d.row_key ->> 'id' = h.subscription_id::text))
   ORDER BY h.id
     FOR UPDATE OF h
), kept AS (
  INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
    SELECT 'renewal_handover', 'update', jsonb_build_object('id', l.id),
        jsonb_build_object('confirmed_at', l.old_at, 'confirmed_by', l.old_by, 'outcome', l.old_outcome,
          'confirmed_generation', l.old_generation, 'reopened', l.old_reopened),
        'hub', NULL
      FROM late l
)
UPDATE hub.renewal_handover h
   SET confirmed_at = l.confirmed_at, confirmed_by = l.confirmed_by, outcome = l.outcome,
       confirmed_generation = l.generation, reopened = false
  FROM late l WHERE h.id = l.id;
