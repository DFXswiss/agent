-- 20261227215838_credit_account_opened_at: when an account was opened by hand with credit on it
-- requires: 20261227193500_credit_account_refilled_at
--
-- An organization without an account counts with the start credit. Without any start credit its credit is used up, and
-- the first credit given by hand is an INSERT, which the trigger of a changed balance never saw: the time a session
-- waited for that credit counted as the delay of its device (Review 2 of #3481).
--
-- `hub.credit_account.opened_at`: when an account was opened by hand with more on it than the pending charges, while a
-- price list was in force; NULL for every other account. Whether that ended used up credit depends on the start credit,
-- which only the hub knows, so it is a time of its own beside `refilled_at` (`agent_hub.billing.credit.refilled_sql`).
-- The accounts the hub opens carry their balance as booked and get none. Additive: no row changes, and the previous hub
-- code runs on this schema.

ALTER TABLE hub.credit_account ADD COLUMN opened_at timestamptz NULL;

CREATE OR REPLACE FUNCTION hub.credit_account_refilled() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  changed CONSTANT timestamptz := clock_timestamp();
  pending CONSTANT numeric :=
    COALESCE((SELECT sum(p.amount_micro_usd) FROM hub.charge_pending p WHERE p.org_id = NEW.org_id), 0);
BEGIN
  IF NEW.balance_micro_usd - pending > 0
     AND EXISTS (SELECT 1 FROM hub.price_list l WHERE l.valid_from <= changed) THEN
    IF TG_OP = 'INSERT' THEN
      NEW.opened_at := changed;
    ELSIF OLD.balance_micro_usd - pending <= 0 THEN
      NEW.refilled_at := changed;
    END IF;
  END IF;
  RETURN NEW;
END
$$;

CREATE TRIGGER credit_account_opened BEFORE INSERT ON hub.credit_account FOR EACH ROW
  WHEN (NEW.balance_micro_usd > 0 AND NEW.balance_micro_usd <> NEW.booked_micro_usd AND NEW.opened_at IS NULL)
  EXECUTE FUNCTION hub.credit_account_refilled();
ALTER TABLE hub.credit_account ENABLE ALWAYS TRIGGER credit_account_opened;
