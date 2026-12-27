-- 20261227164500_credit_account_refilled: when the used up credit of an organization was last filled up again
--
-- A session paused for model quota waits also while the credit of its organization is used up. The hub measures since
-- when such a session could take its prompt (`agent_hub.scheduler.delivery`, `_PAID_SINCE`), and the history of the
-- credits cannot tell it: a balance set by hand is recorded only at the next settle, with the time of that settle and
-- without the charges that waited for their booking (Reviews 2 of #3290).
--
-- `hub.credit_account.refilled_at`: the last time the balance, less the pending charges, rose from zero or less to more
-- than zero while a price list was in force; NULL when it never did. The hub's own bookings write it
-- (`agent_hub.billing.credit._store`: they set `booked_micro_usd` as well). For a balance changed by hand in the
-- database the trigger writes it at the change itself. Additive: no row changes, and the previous hub code runs on this
-- schema.

ALTER TABLE hub.credit_account ADD COLUMN refilled_at timestamptz NULL;

CREATE FUNCTION hub.credit_account_refilled() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  pending CONSTANT numeric :=
    COALESCE((SELECT sum(p.amount_micro_usd) FROM hub.charge_pending p WHERE p.org_id = NEW.org_id), 0);
BEGIN
  IF OLD.balance_micro_usd - pending <= 0 AND NEW.balance_micro_usd - pending > 0
     AND EXISTS (SELECT 1 FROM hub.price_list l WHERE l.valid_from <= now()) THEN
    NEW.refilled_at := now();
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER credit_account_refilled BEFORE UPDATE ON hub.credit_account FOR EACH ROW
  WHEN (NEW.balance_micro_usd > OLD.balance_micro_usd AND NEW.balance_micro_usd <> NEW.booked_micro_usd)
  EXECUTE FUNCTION hub.credit_account_refilled();
ALTER TABLE hub.credit_account ENABLE ALWAYS TRIGGER credit_account_refilled;
