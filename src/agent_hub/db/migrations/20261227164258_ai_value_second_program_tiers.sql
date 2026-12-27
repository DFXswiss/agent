-- 20261227164258_ai_value_second_program_tiers: the subscription tiers of the second provider beside those of the first (ADR-1164 amendment)
-- requires: 20261214135959_ai_value_settings
--
-- The AI value overview counts the subscriptions of both agent programs alike (ADR-1164 as amended on 2026-12-27), so an
-- admin prices and assigns the plans of both providers. The closed list of `tier` (`agent_hub.costs.value.TIERS`) grows
-- by the eight plans of the second provider in both settings tables:
--
-- - `hub.subscription_tier_price.tier` (text, NOT NULL)
-- - `hub.subscription_tier_assignment.tier` (text, NULL: no tier)
--
-- Both lists only admit more than before: every stored price and assignment stays as it is and keeps its meaning, no row
-- is written, and the previous hub code runs on this schema unchanged, because it writes none of the new values. Each
-- table is read once to check its rows; they hold one row per change an admin made.

ALTER TABLE hub.subscription_tier_price
  DROP CONSTRAINT subscription_tier_price_tier_check,
  ADD CONSTRAINT subscription_tier_price_tier_check CHECK (tier IN (
    'pro', 'max_5x', 'max_20x', 'team_standard', 'team_premium', 'enterprise',
    'openai_plus', 'openai_pro_100', 'openai_pro_200', 'openai_pro_500',
    'openai_business_standard', 'openai_business_premium', 'openai_enterprise', 'openai_edu'
  ));
ALTER TABLE hub.subscription_tier_assignment
  DROP CONSTRAINT subscription_tier_assignment_tier_check,
  ADD CONSTRAINT subscription_tier_assignment_tier_check CHECK (tier IN (
    'pro', 'max_5x', 'max_20x', 'team_standard', 'team_premium', 'enterprise',
    'openai_plus', 'openai_pro_100', 'openai_pro_200', 'openai_pro_500',
    'openai_business_standard', 'openai_business_premium', 'openai_enterprise', 'openai_edu'
  ));
