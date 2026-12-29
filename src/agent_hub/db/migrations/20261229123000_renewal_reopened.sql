-- 20261229123000_renewal_reopened: a renewal opened again is marked and waits for an executor that compares (ADR-538)
-- requires: 20261229104700_renewal_reopened_ended
-- requires: 20261229090300_renewal_proof
-- requires: 20261210092540_row_history
-- requires: 20261227125214_credential_update_history
--
-- ADR-538 section 7 step P2, 02-data-model.md section 2.7. 20261229090300_renewal_proof opened every confirmed renewal
-- again whose confirmation may have meant another login. 20261229104700_renewal_reopened_ended ended those again whose
-- record was written more than once since. That lost logins: an executor recognises the login by its refresh token,
-- whatever the version (`renewal.follows`), so two edits of the owner were enough to end a renewal that was never
-- stored, with the only copy of the rotated refresh token. And it left rows open to every executor, also to one that
-- does not compare the expiry and may write an older access token over a newer one. The number of writes is not the
-- rule: a renewal opened again stays recoverable, and only an executor that compares (`central.renewal_freshness`) gets
-- it.
--
-- `reopened` marks a renewal that is open again although it holds a confirmation. The hub code of before reads
-- `confirmed_at` alone, so to it such a row is confirmed: it neither lists it nor confirms it, while it runs beside the
-- new code and after a rollback. The row waits unchanged until the new code runs and such an executor asks. The new
-- code takes a row for open when `confirmed_at` is NULL or `reopened` is true, and a confirmation sets `reopened` to
-- false with the values of its own. The CHECK keeps the rule that a marked row looks confirmed.
--
-- The trigger `renewal_handover_reopened` gives a new copy of a marked renewal, for an executor certified again or a
-- further one, the mark and the former confirmation of its sibling, whichever hub code stores it. Without it a copy the
-- code of before stores would be open to every executor.
--
-- The rows that are marked:
--
-- 1. What 20261229090300_renewal_proof opened and is still open.
-- 2. What 20261229104700_renewal_reopened_ended ended, found by the entry it left in `hub.row_history`, unless the
--    record is gone or its ID was removed since. The ID was not removed since when the present record has the row's
--    generation, or when `hub.row_history` keeps the version with that generation and no later removal of the ID, or when
--    no removal of the ID is kept at all.
-- 3. The open copies of the same renewal that were stored later.
--
-- Not marked is a renewal one of whose copies has another end than a refusal that is not in doubt: one confirmed since,
-- or one 20261229090300_renewal_proof left alone. Each open row gets its former confirmation back, a later copy that of
-- its sibling, with its own generation as `confirmed_generation`, as the trigger `renewal_handover_proof` asks. What
-- the rows held is kept in `hub.row_history` (rule E-66). The ALTER TABLE holds the table until the end, so no
-- confirmation comes in between; the rows are locked in the order of their ID as everywhere.
--
-- The result is the same when a database applies all three migrations in one go. What stays: an executor of a release
-- before that took such a row already writes it without the comparison, and a renewal whose record is gone, or whose ID
-- was removed since, is not recovered; where its login no longer works, the person signs in again.

ALTER TABLE hub.renewal_handover
  ADD COLUMN reopened boolean NOT NULL DEFAULT false,
  ADD CONSTRAINT renewal_handover_reopened CHECK (NOT reopened OR (confirmed_at IS NOT NULL AND generation IS NOT NULL));

WITH opened AS (
  SELECT DISTINCT ON (r.row_key ->> 'id') (r.row_key ->> 'id')::uuid AS id,
      (r.old_values ->> 'confirmed_at')::timestamptz AS confirmed_at,
      (r.old_values ->> 'confirmed_by')::uuid AS confirmed_by,
      r.old_values ->> 'outcome' AS outcome
    FROM hub.row_history r
   WHERE r.table_name = 'renewal_handover' AND r.op = 'update' AND r.old_values ->> 'confirmed_at' IS NOT NULL
   ORDER BY r.row_key ->> 'id', r.changed_at DESC
), doubtful AS (
  SELECT h.id, h.device_id, h.subscription_id, h.base_version, h.generation, o.confirmed_at, o.confirmed_by, o.outcome
    FROM hub.renewal_handover h JOIN opened o ON o.id = h.id
   WHERE h.generation IS NOT NULL
     AND (h.confirmed_at IS NULL
       OR (h.confirmed_at = o.confirmed_at AND h.confirmed_by = o.confirmed_by AND h.outcome = o.outcome
         AND EXISTS (SELECT 1 FROM hub.row_history e
           WHERE e.table_name = 'renewal_handover' AND e.op = 'update' AND e.row_key ->> 'id' = h.id::text
             AND e.old_values -> 'confirmed_at' = 'null'::jsonb)
         AND EXISTS (SELECT 1 FROM hub.credential c
           WHERE c.id = h.subscription_id
             AND (encode(sha256(convert_to('agent.dfx.swiss/v1/central-renewal-generation', 'UTF8') || '\x00'::bytea || c.sig), 'hex')
                 = h.generation
               OR EXISTS (SELECT 1 FROM hub.row_history v
                 WHERE v.table_name = 'credential' AND v.op = 'update' AND v.row_key ->> 'id' = c.id::text
                   AND v.sel_kind IN ('user', 'org') AND v.sel_id = h.owner_id
                   AND encode(sha256(convert_to('agent.dfx.swiss/v1/central-renewal-generation', 'UTF8') || '\x00'::bytea
                       || (v.old_values ->> 'sig')::bytea), 'hex') = h.generation
                   AND NOT EXISTS (SELECT 1 FROM hub.row_history d
                     WHERE d.table_name = 'credential' AND d.op = 'delete' AND d.row_key ->> 'id' = c.id::text
                       AND d.changed_at >= v.changed_at))
               OR NOT EXISTS (SELECT 1 FROM hub.row_history d
                 WHERE d.table_name = 'credential' AND d.op = 'delete' AND d.row_key ->> 'id' = c.id::text)))))
), chosen AS (
  SELECT d.* FROM doubtful d
   WHERE NOT EXISTS (SELECT 1 FROM hub.renewal_handover s
     WHERE s.device_id = d.device_id AND s.subscription_id = d.subscription_id AND s.base_version = d.base_version
       AND s.generation = d.generation AND s.outcome <> 'refused'
       AND NOT EXISTS (SELECT 1 FROM opened o WHERE o.id = s.id AND o.confirmed_at = s.confirmed_at))
), marked AS (
  SELECT h.id, h.confirmed_at IS NULL AS was_open, f.confirmed_at, f.confirmed_by, f.outcome
    FROM hub.renewal_handover h
    JOIN LATERAL (SELECT c.confirmed_at, c.confirmed_by, c.outcome FROM chosen c
      WHERE c.device_id = h.device_id AND c.subscription_id = h.subscription_id AND c.base_version = h.base_version
        AND c.generation = h.generation
      ORDER BY c.id <> h.id, c.id LIMIT 1) f ON true
   WHERE h.confirmed_at IS NULL OR h.id IN (SELECT c.id FROM chosen c)
   ORDER BY h.id
     FOR UPDATE OF h
), kept AS (
  INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
    SELECT 'renewal_handover', 'update', jsonb_build_object('id', m.id),
        jsonb_build_object('reopened', false) || CASE WHEN m.was_open
          THEN jsonb_build_object('confirmed_at', NULL, 'confirmed_by', NULL, 'outcome', NULL, 'confirmed_generation', NULL)
          ELSE jsonb_build_object() END,
        'hub', NULL
      FROM marked m
)
UPDATE hub.renewal_handover h
   SET confirmed_at = m.confirmed_at, confirmed_by = m.confirmed_by, outcome = m.outcome,
       confirmed_generation = h.generation, reopened = true
  FROM marked m WHERE h.id = m.id;

-- the desired state of a central executor reads its marked hand-overs beside its open ones on every poll
CREATE INDEX renewal_handover_reopened_open ON hub.renewal_handover (executor_id, executor_seq, created_at)
  WHERE reopened;

CREATE FUNCTION hub.renewal_handover_reopened() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  former record;
BEGIN
  SELECT h.confirmed_at, h.confirmed_by, h.outcome INTO former FROM hub.renewal_handover h
   WHERE h.device_id = NEW.device_id AND h.subscription_id = NEW.subscription_id
     AND h.base_version = NEW.base_version AND h.generation = NEW.generation AND h.reopened
   ORDER BY h.id LIMIT 1;
  IF FOUND THEN
    NEW.confirmed_at := former.confirmed_at;
    NEW.confirmed_by := former.confirmed_by;
    NEW.outcome := former.outcome;
    NEW.confirmed_generation := NEW.generation;
    NEW.reopened := true;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.renewal_handover_reopened() FROM PUBLIC;
CREATE TRIGGER renewal_handover_reopened BEFORE INSERT ON hub.renewal_handover
  FOR EACH ROW WHEN (NEW.generation IS NOT NULL AND NEW.confirmed_at IS NULL)
  EXECUTE FUNCTION hub.renewal_handover_reopened();
