-- 20270102090303_subscription_need_login_ending: a subscription whose login itself ends soon has a cause of its own
-- requires: 20261227164000_subscription_owner_address
--
-- ADR-092, addendum PR-5754. A device reports `login_ending` when the end a login names is near, while the login still
-- works, and only to a hub that announces `subscriptions.login_ends_lead_s`.
--
-- Additive: no row changes, and the previous hub code runs on this schema; it reads a kept `login_ending` as every
-- cause it does not know, and its devices report none.

ALTER TABLE hub.subscription_need DROP CONSTRAINT subscription_need_cause_check;
ALTER TABLE hub.subscription_need ADD CONSTRAINT subscription_need_cause_check
  CHECK (cause IN ('token_expiring', 'token_expired', 'token_refused', 'renewal_failed', 'address_unknown',
    'login_incomplete', 'login_ending', 'unreadable'));
