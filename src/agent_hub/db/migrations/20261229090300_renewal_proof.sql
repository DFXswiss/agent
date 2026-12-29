-- 20261229090300_renewal_proof: a handed-over renewal is confirmed only by naming its login (ADR-538)
-- requires: 20261229075000_renewal_generation
-- requires: 20261210092540_row_history
--
-- ADR-538 section 7 step P2, 02-data-model.md section 2.7. The hub code from before the generations confirms a renewal
-- by its sender, record and replaced version alone. While it runs beside the new code, or after a rollback, a late
-- confirmation of one login also closed the open row of the next login under the same ID. Its sender was then told that
-- its renewal had ended and deleted the only copy of the rotated refresh token.
--
-- `confirmed_generation` is the generation a confirmation names. The trigger `renewal_handover_proof` skips an update
-- that confirms a row with a generation and does not name exactly that one, also the refusal of a single row by its ID.
-- It skips and does not fail, so the previous code answers as for a row confirmed before: it finds nothing to change,
-- and the row stays open until the new code confirms it. A row without a generation is confirmed as before.
--
-- Rows confirmed before this migration carry no such name. One of them can be wrong only when another generation of the
-- same renewal key had a row by then; the confirmation came through a row of that other generation. Nothing tells which
-- of them it ended, so each such row with a generation is open again. The executor takes it once more, finds the login
-- written, replaced or gone, without a request to the provider, and confirms it by name; a login whose sender deleted
-- its copy is written from this one. Every other confirmation stays: a refusal always came by the ID of its own row, and
-- where only one generation has rows it is the one that was meant. What the reopened rows held is kept in
-- `hub.row_history` (rule E-66), and the audit keeps every confirmation.

ALTER TABLE hub.renewal_handover
  ADD COLUMN confirmed_generation text NULL CHECK (confirmed_generation ~ '^[0-9a-f]{64}$');

WITH doubtful AS (
  SELECT h.id, h.confirmed_at, h.confirmed_by, h.outcome FROM hub.renewal_handover h
   WHERE h.generation IS NOT NULL AND h.outcome <> 'refused'
     AND EXISTS (SELECT 1 FROM hub.renewal_handover o
       WHERE o.device_id = h.device_id AND o.subscription_id = h.subscription_id AND o.base_version = h.base_version
         AND o.generation IS DISTINCT FROM h.generation AND o.created_at <= h.confirmed_at)
), kept AS (
  INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
    SELECT 'renewal_handover', 'update', jsonb_build_object('id', d.id),
        jsonb_build_object('confirmed_at', d.confirmed_at, 'confirmed_by', d.confirmed_by, 'outcome', d.outcome),
        'hub', NULL
      FROM doubtful d
)
UPDATE hub.renewal_handover h SET confirmed_at = NULL, confirmed_by = NULL, outcome = NULL
  FROM doubtful d WHERE h.id = d.id;

CREATE FUNCTION hub.renewal_handover_proof() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.generation IS NOT NULL AND OLD.confirmed_at IS NULL AND NEW.confirmed_at IS NOT NULL
      AND NEW.confirmed_generation IS DISTINCT FROM OLD.generation THEN
    RETURN NULL;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.renewal_handover_proof() FROM PUBLIC;
CREATE TRIGGER renewal_handover_proof BEFORE UPDATE ON hub.renewal_handover
  FOR EACH ROW EXECUTE FUNCTION hub.renewal_handover_proof();
