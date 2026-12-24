-- 20261224013500_session_held_holder_backfill: the holder of a live session provisioned before the holder was kept, from the evidence the renewal decided it on before (ADR-1882 amendment, #2371)
-- requires: 20261223201504_session_held_access
--
-- A session provisioned before `20261223180457_session_held_holder` keeps NULL in `runner.session.held_holder`
-- (unknown). This fills only those rows, only for a session not in a final state (`stopped`, `failed`), from the facts
-- the renewal decided the session on before the holder was kept, so no running session is stopped by the upgrade.
-- The runner applies its migrations before its services start (`lifecycle`), so this runs before the first renewal.
-- 1. A session bound to an entry of its organization's pool (`runner.operator_binding`): `entry:<file name>`, the
--    holder `model.access.holder_of` names for that entry (the old renewal renewed exactly that entry,
--    `model.gateways.bound_target`), with `held_access` `subscription` where it is NULL.
-- 2. Every other such session of the first program with an owner and a known access kind - the one that only kept the
--    pool's origin (`runner.operator_origin`) and the one on its owner's own credential: `owner:<owner ID>` with
--    `held_access` its stored `model_access` where NULL. The old renewal of an unbound session renewed the owner's own
--    record of that kind (`model.gateways.owner_target`); a platform key's stamp names its owner the same way.
-- A session of a further program keeps NULL (the record ID its holder names is not stored); its renewal keeps what it
-- holds unless an order or a verified end of a release takes it away (`model.gateways`). It never writes a secret.
-- A NULL row may also be one whose change of the holder the write-ahead of #2311 (`model.access.before_delivery`) left
-- unknown when the delivery was cut off, so a filled holder is only a guess: `runner.session.held_backfilled` marks it
-- (`model.access.backfilled`) until a delivery the guest took, or a withdrawal it took, confirms the row
-- (`model.access.keep_held`); a failed delivery of a marked holder withdraws the access (`credential_undelivered`,
-- `model.gateways._same_holder_kept`), as before the holder was kept. `IF NOT EXISTS` lets the fill run again.
ALTER TABLE runner.session ADD COLUMN IF NOT EXISTS held_backfilled boolean NOT NULL DEFAULT false;

UPDATE runner.session AS s
SET held_holder = 'entry:' || b.file_name,
    held_access = COALESCE(s.held_access, 'subscription'),
    held_backfilled = true
FROM runner.operator_binding AS b
WHERE b.session_id = s.id
  AND s.held_holder IS NULL
  AND s.state NOT IN ('stopped', 'failed');

UPDATE runner.session AS s
SET held_holder = 'owner:' || s.credential_owner::text,
    held_access = COALESCE(s.held_access, s.model_access),
    held_backfilled = true
WHERE s.held_holder IS NULL
  AND s.state NOT IN ('stopped', 'failed')
  AND s.credential_owner IS NOT NULL
  AND s.model_access IN ('subscription', 'api_key', 'platform')
  AND (s.agent_program IS NULL OR s.agent_program = 'claude-code')
  AND NOT EXISTS (SELECT 1 FROM runner.operator_binding AS b WHERE b.session_id = s.id);
