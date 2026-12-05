-- 0047_subscription_account: the Claude account behind each subscription record (HOT-39, ADR-081 section 8;
-- 02-data-model.md section 2.7).
--
-- The hub never sees a token. Whoever holds one - the agent tool that uploads the local login, the device that
-- measures the subscription - names its account as `account_ref` (the hex SHA-256 of `claude-account:` and the
-- provider's account UUID). One row per record keeps the newest naming: `account_ref` NULL when a write named no
-- account (an older client), so a late reading of the previous token cannot name it again (the newer `seen_at` wins).
-- An own subscription (the primary record) whose account is a subscription of one of its owner's organizations is a
-- duplicate: refused when uploaded, skipped by the selection and marked in the list. The row goes with its record.
--
-- Every change is additive: the previous hub code starts on this schema and never reads the table.

CREATE TABLE hub.subscription_account (
  credential_id uuid        PRIMARY KEY REFERENCES hub.credential (id) ON DELETE CASCADE,
  owner_id      uuid        NOT NULL,
  account_ref   text        NULL CHECK (account_ref ~ '^[0-9a-f]{{64}}$'),
  seen_at       timestamptz NOT NULL,
  source        text        NOT NULL CHECK (source IN ('upload', 'measured'))
);
CREATE INDEX subscription_account_ref ON hub.subscription_account (account_ref);
CREATE INDEX subscription_account_owner ON hub.subscription_account (owner_id);

REVOKE ALL ON hub.subscription_account FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.subscription_account TO {writer};
