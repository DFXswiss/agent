-- 20261227193500_credit_account_refilled_at: the time of a balance changed by hand is the time of the change
-- requires: 20261227164500_credit_account_refilled
--
-- The trigger of `20261227164500_credit_account_refilled` wrote the start of the transaction (`now()`). In a
-- transaction that ran for a while before it changed the balance, the time a session still waited for the credit counted
-- as the delay of its device (Review 2 of #3290). It writes the time of the change now, and looks at the price list at
-- that same time.
--
-- The trigger asked whether the balance differs from the booked one. A balance set to zero by hand and back to the
-- booked value before the hub settled it kept no time (Review 2 of #3481). A change by hand is told by the booked
-- balance it leaves as it is now; a booking that leaves it as well writes the same time itself.
--
-- Additive: only the function and its trigger are replaced, no row changes, and the previous hub code runs on this
-- schema.

CREATE OR REPLACE FUNCTION hub.credit_account_refilled() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  changed CONSTANT timestamptz := clock_timestamp();
  pending CONSTANT numeric :=
    COALESCE((SELECT sum(p.amount_micro_usd) FROM hub.charge_pending p WHERE p.org_id = NEW.org_id), 0);
BEGIN
  IF OLD.balance_micro_usd - pending <= 0 AND NEW.balance_micro_usd - pending > 0
     AND EXISTS (SELECT 1 FROM hub.price_list l WHERE l.valid_from <= changed) THEN
    NEW.refilled_at := changed;
  END IF;
  RETURN NEW;
END
$$;

DROP TRIGGER credit_account_refilled ON hub.credit_account;
CREATE TRIGGER credit_account_refilled BEFORE UPDATE ON hub.credit_account FOR EACH ROW
  WHEN (NEW.balance_micro_usd > OLD.balance_micro_usd
    AND (NEW.balance_micro_usd <> NEW.booked_micro_usd OR NEW.booked_micro_usd = OLD.booked_micro_usd))
  EXECUTE FUNCTION hub.credit_account_refilled();
ALTER TABLE hub.credit_account ENABLE ALWAYS TRIGGER credit_account_refilled;
