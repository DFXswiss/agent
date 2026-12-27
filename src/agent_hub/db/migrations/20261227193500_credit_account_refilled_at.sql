-- 20261227193500_credit_account_refilled_at: the time of a balance changed by hand is the time of the change
-- requires: 20261227164500_credit_account_refilled
--
-- The trigger of `20261227164500_credit_account_refilled` wrote the start of the transaction (`now()`). In a
-- transaction that ran for a while before it changed the balance, the time a session still waited for the credit counted
-- as the delay of its device (Review 2 of #3290). It writes the time of the change now, and looks at the price list at
-- that same time. Additive: only the function is replaced, no row changes.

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
