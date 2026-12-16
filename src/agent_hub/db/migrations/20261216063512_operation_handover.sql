-- 20261216063512_operation_handover: the boot key and its signature a registration names with its hand-over (ADR-538 section 4b point 1)
-- requires: 20261216020141_central_transfer
--
-- Rule E-62, ADR-538 section 4b point 1; 02-data-model.md section 2.5, 03-api.md section 8.3. A registration that hands
-- its operation to a central executor (`handover: true`, `limits.api` 6, `agent_hub.operations.register`) names the
-- session's boot key, which the executor seals the result to, and the session device's signature over it (label
-- `handover-boot`, 04-crypto.md section 4.15f), which the executor verifies; the hub only stores both with the
-- operation, compares them on a repetition and hands them on. Both are set together with the row and never changed
-- (the table stays `kept`, E-66); NULL for every registration without a hand-over, so every existing row stays as it
-- is. Two nullable columns only: the previous hub code starts on this schema and ignores them. The check is added
-- `NOT VALID`: every existing row holds NULL in both columns, so it holds for them, and no scan of the table runs while
-- the migration holds its lock; every row written from now on is checked.

ALTER TABLE hub.operation ADD COLUMN boot_key bytea NULL, ADD COLUMN boot_sig bytea NULL;
ALTER TABLE hub.operation ADD CONSTRAINT operation_handover_boot CHECK (
  (boot_key IS NULL AND boot_sig IS NULL)
  OR (boot_key IS NOT NULL AND boot_sig IS NOT NULL AND octet_length(boot_key) = 32 AND octet_length(boot_sig) = 64)
) NOT VALID;
