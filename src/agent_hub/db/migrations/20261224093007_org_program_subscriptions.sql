-- 20261224093007_org_program_subscriptions: an organization may own further openai_subscription records next to its primary one (ADR-1882 amendment)
-- requires: 20261221215857_org_program_subscription
-- requires: 20261223172212_subscription_transfer_item_further
--
-- ADR-1882 as amended on 2026-12-24: an organization holds several subscriptions of the second agent program, like its
-- subscriptions of the first one (ADR-1892). A further record is never primary and is addressed by its ID; the one the
-- organization holds already stays its primary record (`credential_owner_primary` still keeps that to one per owner and
-- kind), so no row of `hub.credential` is written here: its ID, bytes, version and mark stay.
--
-- - `credential_org_check`: an organization's `openai_subscription` record may be primary or not; its other kinds as
--   before.
-- - `credential_primary_check`: a record of this kind that is not primary belongs to an organization; a person keeps
--   one login of it, the primary one.
--
-- Both are replaced in one statement, so the table is read once. Both only admit more than before, so every stored row
-- passes, and the previous hub code runs on this schema unchanged: it writes no such record. No route of this release
-- writes one either.
--
-- `subscription_transfer_item_further()` marks an item of a further subscription of either program, so the bound of a
-- start (`orgowned._PENDING_FURTHER`) counts both. No stored item changes: no further record of the second program
-- exists before this migration, and an item of a primary record stays unmarked.

ALTER TABLE hub.credential
  DROP CONSTRAINT credential_org_check,
  DROP CONSTRAINT credential_primary_check,
  ADD CONSTRAINT credential_org_check CHECK (
    owner_kind = 'user'
    OR (kind IN ('github', 'claude_subscription') AND NOT is_primary)
    OR kind = 'openai_subscription'
  ),
  ADD CONSTRAINT credential_primary_check CHECK (
    is_primary
    OR kind IN ('github', 'claude_subscription', 'mailbox', 'personal_rules')
    OR (kind = 'openai_subscription' AND owner_kind = 'org')
  );

-- the function of 20261223172212_subscription_transfer_item_further with the second program's kind; its trigger stays
CREATE OR REPLACE FUNCTION hub.subscription_transfer_item_further() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.further IS NULL THEN
    NEW.further := EXISTS (SELECT 1 FROM hub.credential c WHERE c.id = NEW.credential_id
      AND c.kind IN ('claude_subscription', 'openai_subscription') AND NOT c.is_primary);
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_transfer_item_further() FROM PUBLIC;
