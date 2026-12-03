-- 0065_scope_key_wrapper: the platform device that sealed a user's credential key for the platform key (ADR-470,
-- 05-runner.md section 2.5b, 02-data-model.md section 4 `scope_key`).
--
-- A user's `CK` taken through the platform key (scope `cred`, source `platform`, `0063_platform_key`) keeps its wrapper
-- and the `seq` of the wrapper's certification in the verified platform log; the device drops the key once that
-- certification is no longer valid (a decertification, also one followed by a new certification with new keys). NULL for
-- every other row. Such keys stored before this migration have no known wrapper, so they are deleted here: the next
-- reconcile run takes them again from the rows of certified platform devices, with their wrapper.

ALTER TABLE runner.scope_key ADD COLUMN wrapped_by uuid NULL;
ALTER TABLE runner.scope_key ADD COLUMN wrapper_seq bigint NULL;
ALTER TABLE runner.scope_key ADD CONSTRAINT scope_key_wrapped_by_check CHECK (
    (wrapped_by IS NULL) = (wrapper_seq IS NULL)
    AND (wrapped_by IS NULL OR (scope = 'cred' AND source = 'platform' AND wrapper_seq >= 0))
);
DELETE FROM runner.scope_key WHERE scope = 'cred' AND source = 'platform';
