-- 20270102090303_subscription_need_login_ending: a subscription whose login itself ends soon has a cause of its own
-- requires: 20261227164000_subscription_owner_address
--
-- ADR-092, addendum PR-5754. A device reports `login_ending` when the end a login names is near, while the login still
-- works, and only to a hub that announces `subscriptions.login_ends_lead_s`.
--
-- `credential.login_ends_at`: when the login of a subscription record itself ends, as a device read it in the sealed
-- record and told with a reading; NULL while none did or the record names no end. It is a time and no secret, and the
-- lists of subscriptions show it.
--
-- Additive: no row changes, and the previous hub code runs on this schema; it reads a kept `login_ending` as every
-- cause it does not know, and its devices report none. It never names the column, so the former time outlasts a new
-- login it stores, until the next reading a hub of this change takes. 20270101060001_credential_lock_order locks both
-- tables together with those the other pending migrations change.

ALTER TABLE hub.credential ADD COLUMN login_ends_at timestamptz NULL;
ALTER TABLE hub.subscription_need DROP CONSTRAINT subscription_need_cause_check;
ALTER TABLE hub.subscription_need ADD CONSTRAINT subscription_need_cause_check
  CHECK (cause IN ('token_expiring', 'token_expired', 'token_refused', 'renewal_failed', 'address_unknown',
    'login_incomplete', 'login_ending', 'unreadable'));
