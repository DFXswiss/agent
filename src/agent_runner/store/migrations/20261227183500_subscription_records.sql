-- 20261227183500_subscription_records: every subscription of both programs in one cache and one renewal table, by record ID (ADR-1882)
-- requires: 0033_subscription_renewal
-- requires: 20261214101500_credential_renewal
-- requires: 20261224224035_program_renewal
-- requires: 20261214074500_session_agent_program
-- requires: 20261223201504_session_held_access
--
-- Owner decision of 2026-12-27: no subscription is a primary one. This device kept one record per owner and kind apart:
-- in `runner.credential_cache` instead of `runner.subscription_cache`, and its unconfirmed renewal in
-- `runner.credential_renewal` instead of a table by record ID. Now `runner.subscription_cache` holds every subscription
-- record of both programs, of persons and of organizations, and `runner.subscription_renewal` every renewal the hub has
-- not confirmed; `runner.credential_cache` keeps the records of the other kinds.
--
-- `runner.own_order` names the record a form without an ID means for an owner and kind (`/v1/device/credentials`, an
-- order of the source `own` that names none): the forms a hub before `subscriptions.api` 11 has.
--
-- Nothing is lost. A cached record is a copy of the hub's: of two copies of one record the newer version stays. A renewal
-- is the only copy of a refresh token the provider has rotated: its sealed bytes and its `created_at` move as they are,
-- and of two for one record the one of the newer version stays. The migration runs in one transaction: a renewal that
-- cannot be moved - its header names no record ID - fails it, and nothing is changed.

CREATE TABLE runner.own_order (
    owner_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('claude_subscription', 'openai_subscription')),
    id uuid NOT NULL UNIQUE REFERENCES runner.subscription_cache (id) ON DELETE CASCADE,
    PRIMARY KEY (owner_id, kind)
);

INSERT INTO runner.subscription_cache (id, owner_id, is_primary, version, record)
    SELECT DISTINCT ON (record->'header'->>'id') (record->'header'->>'id')::uuid, owner_id, true, version, record
        FROM runner.credential_cache
        WHERE kind IN ('claude_subscription', 'openai_subscription') AND record->'header'->>'id' IS NOT NULL
        ORDER BY record->'header'->>'id', version DESC
    ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id, version = EXCLUDED.version, record = EXCLUDED.record
        WHERE runner.subscription_cache.version < EXCLUDED.version;

INSERT INTO runner.own_order (owner_id, kind, id)
    SELECT c.owner_id, c.kind, s.id FROM runner.credential_cache c
        JOIN runner.subscription_cache s ON s.id::text = c.record->'header'->>'id' AND s.owner_id = c.owner_id
        WHERE c.kind IN ('claude_subscription', 'openai_subscription');
-- a marked record whose copy under its owner is not there
INSERT INTO runner.own_order (owner_id, kind, id)
    SELECT DISTINCT ON (owner_id, record->'header'->>'kind') owner_id, record->'header'->>'kind', id
        FROM runner.subscription_cache WHERE is_primary AND record->'header'->>'kind' IS NOT NULL
        ORDER BY owner_id, record->'header'->>'kind', version DESC, id
    ON CONFLICT DO NOTHING;

-- the gateway of a live session of the first program names the subscription it holds, as the second program's does
UPDATE runner.session s SET held_holder = s.held_holder || ':' || o.id::text
    FROM runner.own_order o
    WHERE o.kind = 'claude_subscription' AND s.held_access = 'subscription'
        AND s.held_holder = 'owner:' || o.owner_id::text AND s.agent_program = 'claude-code';

DELETE FROM runner.credential_cache WHERE kind IN ('claude_subscription', 'openai_subscription');
ALTER TABLE runner.subscription_cache DROP COLUMN is_primary;

ALTER TABLE runner.subscription_renewal
    ADD COLUMN kind text NOT NULL DEFAULT 'claude_subscription'
        CHECK (kind IN ('claude_subscription', 'openai_subscription'));
ALTER TABLE runner.subscription_renewal ALTER COLUMN kind DROP DEFAULT;

INSERT INTO runner.subscription_renewal (id, owner_id, kind, base_version, base_record, record, created_at)
    SELECT id, owner_id, 'openai_subscription', base_version, base_record, record, created_at
        FROM runner.program_renewal
    ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id, kind = EXCLUDED.kind,
        base_version = EXCLUDED.base_version, base_record = EXCLUDED.base_record, record = EXCLUDED.record,
        created_at = EXCLUDED.created_at
        WHERE runner.subscription_renewal.base_version < EXCLUDED.base_version;
-- a header without an ID gives NULL, which the primary key refuses: the migration fails and nothing is changed
INSERT INTO runner.subscription_renewal (id, owner_id, kind, base_version, base_record, record, created_at)
    SELECT DISTINCT ON (record->'header'->>'id') (record->'header'->>'id')::uuid, owner_id, kind, base_version,
            base_record, record, created_at
        FROM runner.credential_renewal
        ORDER BY record->'header'->>'id', base_version DESC, created_at DESC
    ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id, kind = EXCLUDED.kind,
        base_version = EXCLUDED.base_version, base_record = EXCLUDED.base_record, record = EXCLUDED.record,
        created_at = EXCLUDED.created_at
        WHERE runner.subscription_renewal.base_version < EXCLUDED.base_version;

DROP TABLE runner.program_renewal;
DROP TABLE runner.credential_renewal;
