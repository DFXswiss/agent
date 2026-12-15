-- 20261214101500_credential_renewal: Renewals of an owner's own subscription login not yet confirmed by the hub (owner decision of 2026-12-14, the mechanism of 0033_subscription_renewal)
-- requires: 0033_subscription_renewal
--
-- The second agent program's `openai_subscription` is an owner record of `/v1/device/credentials` (one per owner and
-- kind), not a record of `/v1/device/subscriptions`, so its renewals get a table of their own, built exactly like
-- `runner.subscription_renewal` (ADR-092 section 2): the provider's answer to a renewal is sealed as the next record
-- version (ciphertext under the owner's `CK`, signed by this device) and stored here before it is written to the hub;
-- the provider has rotated the refresh token by then, so the row is its only copy until the write is confirmed. The
-- row goes once the hub confirmed the write, a newer login won or the record is gone. `base_record` is the sealed
-- record the renewal replaces (to tell an edit from a newer login after a `version_conflict`). No plaintext token is
-- ever stored.
CREATE TABLE runner.credential_renewal (
    owner_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{0,63}$'),
    base_version integer NOT NULL CHECK (base_version > 0),
    base_record jsonb NOT NULL,
    record jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, kind)
);
