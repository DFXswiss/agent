-- 20261224224035_program_renewal: Renewals of an organization's further subscription logins of the second agent program not yet confirmed by the hub, by record ID (ADR-1882 as amended on 2026-12-24)
-- requires: 20261214101500_credential_renewal
--
-- An organization holds several `openai_subscription` records (ADR-1882 as amended on 2026-12-24).
-- `runner.credential_renewal` holds one renewal per owner and kind, so a second pending renewal of an organization would
-- overwrite the first one - the only copy of the refresh token the provider has rotated. This table holds the pending
-- renewals of the further records (`/v1/device/subscriptions/{id}`), one row per record. The renewal of a primary record
-- (`/v1/device/credentials`) stays in `runner.credential_renewal`, the only table the release before this one reads, so
-- neither the upgrade nor a rollback loses one that is pending. As there, a row is the sealed next record version, stored
-- before it is written to the hub, with the sealed record it replaces (ciphertext under the owner's `CK`, signed by this
-- device), and it goes once the hub confirmed the write, a newer login won or the record is gone. No plaintext token is
-- ever stored.
CREATE TABLE runner.program_renewal (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL,
    base_version integer NOT NULL CHECK (base_version > 0),
    base_record jsonb NOT NULL,
    record jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
