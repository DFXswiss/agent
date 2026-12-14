-- 20261214090514_referral_credit: referral credit: the relation of a referred organization, the purchased and other credit of every organization and the cover of every charge
-- requires: 0001_hub
-- requires: 0014_billing
--
-- Rule E-84 (ADR-1104, 12-billing.md section 11): whoever brought a customer to the platform receives 10 % of every
-- VM charge of that customer that purchased credit paid, as platform credit, without a time limit.
-- It uses `hub.invite`, `hub.org` and `hub.refuse_change()` of `0001_hub` and `hub.credit_entry` and
-- `hub.credit_account` of `0014_billing`.
--
-- - `credit_entry.kind` gains `purchase` (credit the organization paid for, recorded by the operator) and `referral`
--   (the credit of a referral, booked by the hub).
-- - `referral` [AO]: the referred organization (`org_id`, the private organization a platform user invitation
--   created), the organization that receives the credit (`referrer_org_id`, the private organization of the user who
--   created the invitation), the invitation and the moment from which its charges count (`since`). The rows of the
--   organizations that exist already are taken from the stored invitations below, with `since` = the time of this
--   migration: no charge booked before it earns credit.
-- - `credit_origin`: per organization the part of its credit that was purchased, the part that was not (start credit,
--   operator credit, referral credit, hand-set balances), the deficit (charges no credit covered) with its earning
--   runtime part, and the newest credit entry they include (`entry_n`). The settle job keeps it; purchased + other -
--   deficit is the settled balance. The rows of the existing accounts start from their booked balance as credit that
--   was not purchased.
-- - `charge_cover` [AO]: for every settled charge the part purchased credit covered, the part other credit covered and
--   the part no credit covered, exactly once per charge.
-- - `referral_credit` [AO]: every earning of a referrer, exactly once per source - a charge of the referred
--   organization (`charge_id`) or its purchase that paid earning runtime deficit (`referred_org_id`, `paid_entry_n`) -
--   with the invitation, the earning part and the rate.
-- - `referral_booking` [AO]: the credit entry of the referrer that booked an earning; an earning without a row is not
--   booked yet, and one entry books many earnings.
--
-- Nothing is deleted (E-66): the four record tables refuse every change, `credit_origin` is only updated.

ALTER TABLE hub.credit_entry DROP CONSTRAINT credit_entry_kind_check;
ALTER TABLE hub.credit_entry ADD CONSTRAINT credit_entry_kind_check
  CHECK (kind IN ('start', 'grant', 'set', 'manual', 'purchase', 'referral'));

CREATE TABLE hub.referral (
  org_id          uuid        PRIMARY KEY,
  referrer_org_id uuid        NOT NULL,
  invite_id       text        NOT NULL UNIQUE,
  since           timestamptz NOT NULL,
  created_at      timestamptz NOT NULL,
  CHECK (referrer_org_id <> org_id)
);
CREATE INDEX referral_referrer ON hub.referral (referrer_org_id);
CREATE TRIGGER referral_no_change BEFORE UPDATE OR DELETE ON hub.referral
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER referral_no_truncate BEFORE TRUNCATE ON hub.referral
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.referral ENABLE ALWAYS TRIGGER referral_no_change;
ALTER TABLE hub.referral ENABLE ALWAYS TRIGGER referral_no_truncate;

CREATE TABLE hub.credit_origin (
  org_id                    uuid        PRIMARY KEY,
  purchased_micro_usd       bigint      NOT NULL CHECK (purchased_micro_usd >= 0),
  other_micro_usd           bigint      NOT NULL CHECK (other_micro_usd >= 0),
  deficit_micro_usd         bigint      NOT NULL CHECK (deficit_micro_usd >= 0),
  deficit_runtime_micro_usd bigint      NOT NULL CHECK (deficit_runtime_micro_usd >= 0),
  entry_n                   integer     NOT NULL CHECK (entry_n >= 0),
  updated_at                timestamptz NOT NULL,
  CHECK (deficit_runtime_micro_usd <= deficit_micro_usd)
);

CREATE TABLE hub.charge_cover (
  charge_id           uuid        PRIMARY KEY,
  org_id              uuid        NOT NULL,
  at                  timestamptz NOT NULL,
  amount_micro_usd    bigint      NOT NULL CHECK (amount_micro_usd >= 0),
  purchased_micro_usd bigint      NOT NULL CHECK (purchased_micro_usd >= 0),
  other_micro_usd     bigint      NOT NULL CHECK (other_micro_usd >= 0),
  uncovered_micro_usd bigint      NOT NULL CHECK (uncovered_micro_usd >= 0),
  CHECK (purchased_micro_usd + other_micro_usd + uncovered_micro_usd = amount_micro_usd)
);
CREATE INDEX charge_cover_org ON hub.charge_cover (org_id, at);
CREATE TRIGGER charge_cover_no_change BEFORE UPDATE OR DELETE ON hub.charge_cover
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER charge_cover_no_truncate BEFORE TRUNCATE ON hub.charge_cover
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.charge_cover ENABLE ALWAYS TRIGGER charge_cover_no_change;
ALTER TABLE hub.charge_cover ENABLE ALWAYS TRIGGER charge_cover_no_truncate;

CREATE TABLE hub.referral_credit (
  id                uuid        PRIMARY KEY,
  org_id            uuid        NOT NULL,
  invite_id         text        NOT NULL,
  referred_org_id   uuid        NOT NULL,
  charge_id         uuid        NULL UNIQUE,
  paid_entry_n      integer     NULL CHECK (paid_entry_n >= 1),
  earning_micro_usd bigint      NOT NULL CHECK (earning_micro_usd > 0),
  rate_percent      integer     NOT NULL CHECK (rate_percent > 0 AND rate_percent <= 100),
  at                timestamptz NOT NULL,
  UNIQUE (referred_org_id, paid_entry_n),
  CHECK ((charge_id IS NULL) <> (paid_entry_n IS NULL))
);
CREATE INDEX referral_credit_org ON hub.referral_credit (org_id);
CREATE TRIGGER referral_credit_no_change BEFORE UPDATE OR DELETE ON hub.referral_credit
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER referral_credit_no_truncate BEFORE TRUNCATE ON hub.referral_credit
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.referral_credit ENABLE ALWAYS TRIGGER referral_credit_no_change;
ALTER TABLE hub.referral_credit ENABLE ALWAYS TRIGGER referral_credit_no_truncate;

CREATE TABLE hub.referral_booking (
  credit_id uuid        PRIMARY KEY,
  org_id    uuid        NOT NULL,
  entry_n   integer     NOT NULL CHECK (entry_n >= 1),
  at        timestamptz NOT NULL
);
CREATE INDEX referral_booking_entry ON hub.referral_booking (org_id, entry_n);
CREATE TRIGGER referral_booking_no_change BEFORE UPDATE OR DELETE ON hub.referral_booking
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER referral_booking_no_truncate BEFORE TRUNCATE ON hub.referral_booking
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.referral_booking ENABLE ALWAYS TRIGGER referral_booking_no_change;
ALTER TABLE hub.referral_booking ENABLE ALWAYS TRIGGER referral_booking_no_truncate;

-- The relations of the organizations that exist: a private organization created through a platform user invitation
-- of a user whose own private organization existed when it was created.
INSERT INTO hub.referral (org_id, referrer_org_id, invite_id, since, created_at)
SELECT DISTINCT ON (o.id) o.id, r.id, i.id, now(), now()
  FROM hub.org o
  JOIN hub.invite i ON i.scope = 'platform' AND i.kind = 'user' AND i.used_by = o.created_by AND i.used_at IS NOT NULL
  JOIN hub.org r ON r.private AND r.created_by = i.created_by AND r.created_at <= o.created_at AND r.id <> o.id
 WHERE o.private
 ORDER BY o.id, r.created_at, r.id;

-- The credit of every existing account counts as credit that was not purchased (E-14: no purchase existed); a
-- negative balance is a deficit that earns nothing (it arose before any relation counted).
INSERT INTO hub.credit_origin (org_id, purchased_micro_usd, other_micro_usd, deficit_micro_usd,
                               deficit_runtime_micro_usd, entry_n, updated_at)
SELECT a.org_id, 0, GREATEST(a.booked_micro_usd, 0), GREATEST(-a.booked_micro_usd, 0), 0,
       COALESCE((SELECT max(e.n) FROM hub.credit_entry e WHERE e.org_id = a.org_id), 0), now()
  FROM hub.credit_account a;

REVOKE ALL ON hub.referral, hub.credit_origin, hub.charge_cover, hub.referral_credit, hub.referral_booking
  FROM PUBLIC;
GRANT SELECT, INSERT ON hub.referral, hub.charge_cover, hub.referral_credit, hub.referral_booking TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.credit_origin TO {writer};
