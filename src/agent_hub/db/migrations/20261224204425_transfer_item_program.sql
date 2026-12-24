-- 20261224204425_transfer_item_program: the pending items of further subscriptions are counted per agent program (ADR-1882 amendment)
-- requires: 20261223172212_subscription_transfer_item_further
-- requires: 20261224093007_org_program_subscriptions
--
-- ADR-1882 as amended on 2026-12-24 (owner decision): each agent program has a limit of its own for the further
-- subscriptions of an owner, so the bound of a transfer's start counts the pending items of one program
-- (`orgowned._PENDING_FURTHER`).
--
-- `hub.subscription_transfer_item.further_kind`: the kind of the further subscription an item moves, NULL for an item of
-- a primary record or of an unknown one (`further` false). The trigger function `subscription_transfer_item_further()`
-- sets it with the mark `further`, by the same one probe of the primary key of `hub.credential`; its trigger stays. A
-- row that brings the mark without the kind (the file of a backup from before) takes the kind of its record, else the
-- first program's, the only one whose further subscriptions a job moved before this migration.
--
-- Backfill: every marked item moves a further subscription of the first program (`orgowned.movable`), so no record is
-- read. Production holds few items: the transfers of ADR-1892 are started by hand.
--
-- The partial index names the program after the target and replaces `subscription_transfer_item_further_pending`, whose
-- predicate and first column it keeps, so the previous hub code runs on this schema unchanged: its count over both
-- programs reads the new index, and its inserts go through the trigger.

ALTER TABLE hub.subscription_transfer_item ADD COLUMN further_kind text NULL;

UPDATE hub.subscription_transfer_item SET further_kind = 'claude_subscription' WHERE further;

ALTER TABLE hub.subscription_transfer_item ADD CONSTRAINT subscription_transfer_item_further_kind_check CHECK (
  further = (further_kind IS NOT NULL) AND further_kind IN ('claude_subscription', 'openai_subscription')
);

-- the function of 20261224093007_org_program_subscriptions with the kind beside the mark
CREATE OR REPLACE FUNCTION hub.subscription_transfer_item_further() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.further IS NULL OR (NEW.further AND NEW.further_kind IS NULL) THEN
    NEW.further_kind := (SELECT c.kind FROM hub.credential c WHERE c.id = NEW.credential_id
      AND c.kind IN ('claude_subscription', 'openai_subscription') AND NOT c.is_primary);
    IF NEW.further THEN
      NEW.further_kind := COALESCE(NEW.further_kind, 'claude_subscription');
    ELSE
      NEW.further := NEW.further_kind IS NOT NULL;
    END IF;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.subscription_transfer_item_further() FROM PUBLIC;

CREATE INDEX subscription_transfer_item_further_kind_pending
  ON hub.subscription_transfer_item (to_owner, further_kind) WHERE state = 'pending' AND further;
DROP INDEX hub.subscription_transfer_item_further_pending;
