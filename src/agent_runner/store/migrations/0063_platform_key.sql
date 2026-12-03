-- 0063_platform_key: a platform device keeps the platform key and the users' credential keys that came sealed for it
-- (ADR-470, 05-runner.md section 2.5b, 02-data-model.md section 4 `scope_key`).
--
-- The platform key is a scope key of its own scope `platform` (one per epoch, scope ID the nil UUID); a user's `CK`
-- opened with it is an ordinary `cred` key with the source `platform`. Both stay sealed with the storage key like every
-- scope key. `wrapped_by` names the platform device that sealed such a `CK` (NULL for every other row): the device
-- drops the key once its verified platform log no longer certifies that wrapper. Existing rows keep their scope and
-- source.

ALTER TABLE runner.scope_key DROP CONSTRAINT scope_key_scope_check;
ALTER TABLE runner.scope_key ADD CONSTRAINT scope_key_scope_check CHECK (scope IN ('org', 'wg', 'cred', 'platform'));
ALTER TABLE runner.scope_key DROP CONSTRAINT scope_key_source_check;
ALTER TABLE runner.scope_key ADD CONSTRAINT scope_key_source_check
    CHECK (source IN ('package', 'wrap', 'former_agent', 'platform'));
ALTER TABLE runner.scope_key ADD COLUMN wrapped_by uuid NULL;
ALTER TABLE runner.scope_key ADD CONSTRAINT scope_key_wrapped_by_check
    CHECK (wrapped_by IS NULL OR (scope = 'cred' AND source = 'platform'));
