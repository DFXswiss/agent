-- 20261224160514_program_renewal: Renewals of the second agent program's subscription logins not yet confirmed by the hub, by record ID (ADR-1882 as amended on 2026-12-24)
-- requires: 20261214101500_credential_renewal
--
-- An organization holds several `openai_subscription` records (ADR-1882 as amended on 2026-12-24). The table before,
-- `runner.credential_renewal`, holds one renewal per owner and kind, so a second pending renewal of an organization
-- would overwrite the first one - the only copy of the refresh token the provider has rotated. This table holds one
-- row per record. As before, a row is the sealed next record version, stored before it is written to the hub, with the
-- sealed record it replaces (ciphertext under the owner's `CK`, signed by this device), and it goes once the hub
-- confirmed the write, a newer login won or the record is gone. `is_primary`: the owner's one record of
-- `/v1/device/credentials`, else a further record of `/v1/device/subscriptions/{id}`. No plaintext token is ever
-- stored.
CREATE TABLE runner.program_renewal (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL,
    is_primary boolean NOT NULL,
    base_version integer NOT NULL CHECK (base_version > 0),
    base_record jsonb NOT NULL,
    record jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Nothing in flight is lost: every pending renewal of the kind is copied under the record ID its sealed header names;
-- all of them are primary records, the only ones the table before could hold. The rows before stay for a runner of the
-- release before this one; each goes with the renewal it was copied from (`agent_runner.quota.program_renewal`).
INSERT INTO runner.program_renewal (id, owner_id, is_primary, base_version, base_record, record, created_at)
SELECT (record->'header'->>'id')::uuid, owner_id, true, base_version, base_record, record, created_at
FROM runner.credential_renewal WHERE kind = 'openai_subscription';
