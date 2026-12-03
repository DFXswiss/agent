-- 0064_scope_key_wrapper: the platform device that sealed a user's credential key for the platform key (ADR-470,
-- 05-runner.md section 2.5b, 02-data-model.md section 4 `scope_key`).
--
-- A user's `CK` taken through the platform key (scope `cred`, source `platform`, `0063_platform_key`) keeps its wrapper;
-- the device drops the key once its verified platform log no longer certifies that wrapper. NULL for every other row
-- and for such a key stored before this migration (it is kept).

ALTER TABLE runner.scope_key ADD COLUMN wrapped_by uuid NULL;
ALTER TABLE runner.scope_key ADD CONSTRAINT scope_key_wrapped_by_check
    CHECK (wrapped_by IS NULL OR (scope = 'cred' AND source = 'platform'));
