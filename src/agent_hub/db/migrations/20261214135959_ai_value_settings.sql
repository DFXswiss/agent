-- 20261214135959_ai_value_settings: the monthly prices per subscription tier and the tiers of subscriptions of an organization (ADR-1164)
-- requires: 0001_hub
-- requires: 0042_subscription_usage
--
-- The AI value overview (ADR-1164) values an organization's tokens with the cost of its subscriptions. The hub cannot
-- read a subscription's plan (it is sealed in the record), so an organization admin states two settings, kept with
-- their history (`PUT /v1/orgs/{{org}}/costs/value/settings`, `agent_hub.costs.value`; the braces are doubled for
-- `agent_hub.db.migrate.compose`):
--
-- - `subscription_tier_price` [AO]: the monthly price of one subscription of a tier, from `valid_from` on (null: no
--   price from then on). The price of a tier at a time is its row with the latest `valid_from` at or before it; before
--   its first row, the first row applies. `valid_from` is the hub's clock of the write, moved one microsecond past the
--   tier's newest row when the clock has not passed it, so the key stays unique.
-- - `subscription_tier_assignment` [AO]: the tier of a subscription record (null: no tier), newest `set_at` wins. No
--   foreign key: the assignment outlives its record.
--
-- Nothing is updated or deleted (E-66): both tables refuse every change. The index `subscription_usage_org` lets the
-- overview find the subscriptions that served an organization's sessions in a span without a scan of the table.

CREATE TABLE hub.subscription_tier_price (
  org_id                  uuid        NOT NULL,
  tier                    text        NOT NULL
                          CHECK (tier IN ('pro', 'max_5x', 'max_20x', 'team_standard', 'team_premium', 'enterprise')),
  valid_from              timestamptz NOT NULL,
  monthly_price_micro_usd bigint      NULL CHECK (monthly_price_micro_usd BETWEEN 0 AND 1000000000000),
  set_by                  uuid        NOT NULL,
  PRIMARY KEY (org_id, tier, valid_from)
);
CREATE TRIGGER subscription_tier_price_no_change BEFORE UPDATE OR DELETE ON hub.subscription_tier_price
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER subscription_tier_price_no_truncate BEFORE TRUNCATE ON hub.subscription_tier_price
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.subscription_tier_price ENABLE ALWAYS TRIGGER subscription_tier_price_no_change;
ALTER TABLE hub.subscription_tier_price ENABLE ALWAYS TRIGGER subscription_tier_price_no_truncate;

CREATE TABLE hub.subscription_tier_assignment (
  org_id        uuid        NOT NULL,
  credential_id uuid        NOT NULL,
  set_at        timestamptz NOT NULL,
  tier          text        NULL
                CHECK (tier IN ('pro', 'max_5x', 'max_20x', 'team_standard', 'team_premium', 'enterprise')),
  set_by        uuid        NOT NULL,
  PRIMARY KEY (org_id, credential_id, set_at)
);
CREATE TRIGGER subscription_tier_assignment_no_change BEFORE UPDATE OR DELETE ON hub.subscription_tier_assignment
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER subscription_tier_assignment_no_truncate BEFORE TRUNCATE ON hub.subscription_tier_assignment
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.subscription_tier_assignment ENABLE ALWAYS TRIGGER subscription_tier_assignment_no_change;
ALTER TABLE hub.subscription_tier_assignment ENABLE ALWAYS TRIGGER subscription_tier_assignment_no_truncate;

CREATE INDEX subscription_usage_org ON hub.subscription_usage (org_id, slot, credential_id);

REVOKE ALL ON hub.subscription_tier_price, hub.subscription_tier_assignment FROM PUBLIC;
GRANT SELECT, INSERT ON hub.subscription_tier_price, hub.subscription_tier_assignment TO {writer};
