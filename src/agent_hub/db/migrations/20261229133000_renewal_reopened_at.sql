-- 20261229133000_renewal_reopened_at: a renewal opened again keeps that origin, and one that ended gets no copy (ADR-538)
-- requires: 20261229123000_renewal_reopened
-- requires: 20261229090300_renewal_proof
-- requires: 20261210092540_row_history
-- requires: 20261227125214_credential_update_history
--
-- ADR-538 section 7 step P2, ADR-092 section 2, 02-data-model.md section 2.7. `reopened` of
-- 20261229123000_renewal_reopened says that a renewal is open again, and its end clears it. With it went the only trace
-- of the doubt: when the sender asked once more, an executor without a copy got an unmarked one, also one that does not
-- compare the expiry, and could write the older access token over the newer one.
--
-- `reopened_at` is when the renewal was opened again, and nothing clears it: it says for good that only an executor
-- that compares (`central.renewal_freshness`) gets the renewal, while `reopened` says whether the row is open. It is
-- also what the time is counted from for which such a renewal holds back the claims on its record
-- (`agent_hub.credentials.claims`).
--
-- The trigger `renewal_handover_reopened` decides about every new copy with a generation, whichever hub code stores it:
--
-- 1. The renewal ended (`written`, `gone` or `superseded` on a copy that is not open): no copy is stored. The code of
--    before takes that for a copy that is there already and tells the sender the end.
-- 2. The renewal was opened again: the copy is marked, with the origin and the former confirmation of its sibling, also
--    when every copy of before was refused.
-- 3. Otherwise it is stored as it is.
--
-- It first locks the copy of the renewal with the lowest ID, as `renewals.confirm` does, so a copy is either there for
-- the confirmation or not stored after it.
--
-- The rows there are: every copy of a renewal that 20261229123000_renewal_reopened marked gets the origin, found by the
-- entry that migration left in `hub.row_history` and by the mark itself. An open copy of a renewal that ended gets the
-- end of its sibling, and an open one without the mark of a renewal opened again gets the mark: both were stored after
-- the end or the refusal of the marked copy.
--
-- 20261229123000_renewal_reopened asked only for the rows it opened itself whether their record is there and its ID was
-- not removed since; one that was still open it marked without that question. The login of such a row is gone, and an
-- executor would hold it against another login under the same ID. So the same question is asked for every marked copy
-- now, and one that fails it ends with the confirmation it holds, or as `gone` where that is a refusal, which ends no
-- renewal. What the rows held is kept in `hub.row_history` (rule E-66). The ALTER TABLE
-- holds the table until the end, so no confirmation comes in between; the rows are locked in the order of their ID.

ALTER TABLE hub.renewal_handover ADD COLUMN reopened_at timestamptz NULL;

UPDATE hub.renewal_handover h
   SET reopened_at = o.at
  FROM (
    SELECT s.device_id, s.subscription_id, s.base_version, s.generation, coalesce(min(r.changed_at), now()) AS at
      FROM hub.renewal_handover s
      LEFT JOIN hub.row_history r ON r.table_name = 'renewal_handover' AND r.op = 'update'
        AND r.row_key ->> 'id' = s.id::text AND r.old_values -> 'reopened' = 'false'::jsonb
     WHERE s.generation IS NOT NULL AND (s.reopened OR r.changed_at IS NOT NULL)
     GROUP BY s.device_id, s.subscription_id, s.base_version, s.generation
  ) o
 WHERE h.device_id = o.device_id AND h.subscription_id = o.subscription_id AND h.base_version = o.base_version
   AND h.generation = o.generation;

WITH late AS (
  SELECT h.id, h.confirmed_at IS NULL AS was_open, h.reopened AS was_reopened, e.id IS NULL AS reopened,
      h.confirmed_at AS old_at, h.confirmed_by AS old_by, h.outcome AS old_outcome,
      coalesce(e.confirmed_at, f.confirmed_at) AS confirmed_at, coalesce(e.confirmed_by, f.confirmed_by) AS confirmed_by,
      coalesce(e.outcome, f.outcome) AS outcome
    FROM hub.renewal_handover h
    LEFT JOIN LATERAL (SELECT s.id, s.confirmed_at, s.confirmed_by, s.outcome FROM hub.renewal_handover s
      WHERE s.device_id = h.device_id AND s.subscription_id = h.subscription_id AND s.base_version = h.base_version
        AND s.generation = h.generation AND NOT s.reopened AND s.outcome <> 'refused'
      ORDER BY s.confirmed_at, s.id LIMIT 1) e ON true
    LEFT JOIN LATERAL (SELECT s.id, s.confirmed_at, s.confirmed_by, s.outcome FROM hub.renewal_handover s
      WHERE s.device_id = h.device_id AND s.subscription_id = h.subscription_id AND s.base_version = h.base_version
        AND s.generation = h.generation AND s.reopened_at IS NOT NULL AND s.confirmed_at IS NOT NULL
      ORDER BY NOT s.reopened, s.id LIMIT 1) f ON true
   WHERE h.generation IS NOT NULL
     AND ((e.id IS NOT NULL AND (h.confirmed_at IS NULL OR h.reopened)) OR (f.id IS NOT NULL AND h.confirmed_at IS NULL))
   ORDER BY h.id
     FOR UPDATE OF h
), kept AS (
  INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
    SELECT 'renewal_handover', 'update', jsonb_build_object('id', l.id),
        jsonb_build_object('confirmed_at', l.old_at, 'confirmed_by', l.old_by, 'outcome', l.old_outcome)
          || CASE WHEN l.was_open THEN jsonb_build_object('confirmed_generation', NULL) ELSE jsonb_build_object() END
          || CASE WHEN l.was_reopened <> l.reopened THEN jsonb_build_object('reopened', l.was_reopened)
            ELSE jsonb_build_object() END,
        'hub', NULL
      FROM late l
)
UPDATE hub.renewal_handover h
   SET confirmed_at = l.confirmed_at, confirmed_by = l.confirmed_by, outcome = l.outcome,
       confirmed_generation = h.generation, reopened = l.reopened
  FROM late l WHERE h.id = l.id;

WITH stale AS (
  SELECT h.id, h.outcome FROM hub.renewal_handover h
   WHERE h.reopened
     AND NOT EXISTS (SELECT 1 FROM hub.credential c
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
             WHERE d.table_name = 'credential' AND d.op = 'delete' AND d.row_key ->> 'id' = c.id::text)))
   ORDER BY h.id
     FOR UPDATE OF h
), kept AS (
  INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)
    SELECT 'renewal_handover', 'update', jsonb_build_object('id', s.id),
        jsonb_build_object('reopened', true, 'outcome', s.outcome), 'hub', NULL
      FROM stale s
)
UPDATE hub.renewal_handover h
   SET reopened = false, outcome = CASE WHEN s.outcome = 'refused' THEN 'gone' ELSE s.outcome END
  FROM stale s WHERE h.id = s.id;

ALTER TABLE hub.renewal_handover
  ADD CONSTRAINT renewal_handover_reopened_at CHECK (NOT reopened OR reopened_at IS NOT NULL);

CREATE OR REPLACE FUNCTION hub.renewal_handover_reopened() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  former record;
BEGIN
  PERFORM 1 FROM hub.renewal_handover h
   WHERE h.device_id = NEW.device_id AND h.subscription_id = NEW.subscription_id
     AND h.base_version = NEW.base_version AND h.generation = NEW.generation
   ORDER BY h.id LIMIT 1 FOR UPDATE;
  IF NOT FOUND THEN
    RETURN NEW;
  END IF;
  PERFORM 1 FROM hub.renewal_handover h
   WHERE h.device_id = NEW.device_id AND h.subscription_id = NEW.subscription_id
     AND h.base_version = NEW.base_version AND h.generation = NEW.generation
     AND NOT h.reopened AND h.outcome <> 'refused'
   LIMIT 1;
  IF FOUND THEN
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
