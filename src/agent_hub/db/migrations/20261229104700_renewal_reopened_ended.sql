-- 20261229104700_renewal_reopened_ended: a renewal opened again stays open only while it can be of use (ADR-538)
-- requires: 20261229090300_renewal_proof
-- requires: 20261210092540_row_history
-- requires: 20261227125214_credential_update_history
--
-- ADR-538 section 7 step P2, 02-data-model.md section 2.7. 20261229090300_renewal_proof opened every confirmed renewal
-- again whose confirmation may have meant another generation. Some of them were confirmed rightly, and their record was
-- renewed again since with the same refresh token. An executor of the release before that migration does not compare the
-- expiry: it takes such a row, finds the refresh token equal and writes the older access token over the newer one.
--
-- This migration ends every row again that 20261229090300_renewal_proof opened and that is still open, but for two cases,
-- in which the row may hold the only copy of a rotated refresh token:
--
-- 1. The present record of its ID has the row's generation: nothing was written over the record the renewal replaces, so
--    the renewal was never stored, and its write is checked against exactly that version.
-- 2. The present record is the version directly after that one: it is at `base_version` + 1, the version it replaced, as
--    `hub.row_history` keeps it, has the row's generation, and the ID was not removed since. That write may be the mark
--    of a device that lost the race (`relogin`) or the owner's edit of the name, note or use, and an executor merges
--    the renewal into either (`renewal.follows`). The hub cannot open the record, so it cannot tell these from a
--    renewal. Where it is this renewal, the executor finds it stored and confirms it. Where another device renewed the
--    same version and the provider kept the refresh token, an executor of the release before may still store the older
--    access token; the refresh token stays the same, so the next renewal repairs it.
--
-- The generation is computed as `crypto.renewal_generation` does: SHA-256 over the protocol prefix, the label with its
-- zero byte, and the signature of the record. The history keeps the version and the signature of every version a write
-- replaced (`hub.keep_credential_updates`), and an entry for every removal (`credential_history`).
--
-- The rows are found by the entries that migration left in `hub.row_history`, which also hold the confirmation each row
-- gets back; a row that is open for any other reason, or confirmed since, is not touched. `confirmed_generation` is the
-- row's own generation, as the trigger `renewal_handover_proof` asks. What the row held while it was open is kept in
-- `hub.row_history` as well (rule E-66). The rows are locked in the order of their ID, as the hub code locks them.
--
-- A database that applies both migrations in one go gets the same result, and no hub serves between the two. Where a hub
-- served in between, an executor may have taken such a row already; ending it here does not call that write back.
-- What stays: a renewal the hub code from before 20261229090300_renewal_proof ended wrongly, and whose record was written
-- more than once or removed since, is not recovered, as before pull request #4309; where its login no longer works, the
-- person signs in again. No column changes, so the hub code of before runs on this schema unchanged, and a rollback opens nothing again.

WITH reopened AS (
  SELECT DISTINCT ON (r.row_key ->> 'id') (r.row_key ->> 'id')::uuid AS id,
      (r.old_values ->> 'confirmed_at')::timestamptz AS confirmed_at,
      (r.old_values ->> 'confirmed_by')::uuid AS confirmed_by,
      r.old_values ->> 'outcome' AS outcome
    FROM hub.row_history r
   WHERE r.table_name = 'renewal_handover' AND r.op = 'update' AND r.old_values ->> 'confirmed_at' IS NOT NULL
   ORDER BY r.row_key ->> 'id', r.changed_at DESC
), ended AS (
  SELECT h.id, o.confirmed_at, o.confirmed_by, o.outcome
    FROM hub.renewal_handover h JOIN reopened o ON o.id = h.id
   WHERE h.confirmed_at IS NULL AND h.generation IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM hub.credential c
       WHERE c.id = h.subscription_id
         AND encode(sha256(convert_to('agent.dfx.swiss/v1/central-renewal-generation', 'UTF8') || '\x00'::bytea || c.sig), 'hex')
           = h.generation)
     AND NOT EXISTS (SELECT 1 FROM hub.credential c
       JOIN hub.row_history v ON v.table_name = 'credential' AND v.op = 'update' AND v.row_key ->> 'id' = c.id::text
         AND v.sel_kind IN ('user', 'org') AND v.sel_id = h.owner_id
       WHERE c.id = h.subscription_id AND c.version = h.base_version + 1
         AND v.old_values ->> 'version' = h.base_version::text
         AND encode(sha256(convert_to('agent.dfx.swiss/v1/central-renewal-generation', 'UTF8') || '\x00'::bytea
             || (v.old_values ->> 'sig')::bytea), 'hex') = h.generation
         AND NOT EXISTS (SELECT 1 FROM hub.row_history d
           WHERE d.table_name = 'credential' AND d.op = 'delete' AND d.row_key ->> 'id' = c.id::text
             AND d.changed_at >= v.changed_at))
   ORDER BY h.id
     FOR UPDATE OF h
), kept AS (
  INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
    SELECT 'renewal_handover', 'update', jsonb_build_object('id', e.id),
        jsonb_build_object('confirmed_at', NULL, 'confirmed_by', NULL, 'outcome', NULL, 'confirmed_generation', NULL),
        'hub', NULL
      FROM ended e
)
UPDATE hub.renewal_handover h
   SET confirmed_at = e.confirmed_at, confirmed_by = e.confirmed_by, outcome = e.outcome,
       confirmed_generation = h.generation
  FROM ended e WHERE h.id = e.id;
