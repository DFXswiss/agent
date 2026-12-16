-- 20261215104012_subscription_usage_org_credential: the subscriptions that served an organization found per subscription by one index probe (ADR-1164)
-- requires: 0042_subscription_usage
-- requires: 20261214135959_ai_value_settings
--
-- `hub.subscription_usage` is a record table of five-minute slots that only grows. The AI value overview
-- (`agent_hub.costs.value`) asks two things of it: whether a named subscription ever served one of the organization's
-- sessions (the check of `PUT /v1/orgs/{{org}}/costs/value/settings`, `_COUNTED_EVER`), and which subscriptions served
-- one in a span (`GET /v1/orgs/{{org}}/costs/value`, `_SUBSCRIPTIONS`). The index `subscription_usage_org`
-- (`org_id`, `slot`, `credential_id`) of `20261214135959_ai_value_settings` fits neither without reading every row of
-- the organization in the span, and the primary key starts with the subscription but holds the organization only after
-- the slot: the check scanned the table per named subscription (55 to 155 ms at 1.27 million rows). This index holds
-- the organization, then the subscription, then the slot: the check is one probe per subscription, and the read skips
-- from one subscription of the organization to the next and probes each for a slot in the span, so neither grows with
-- the rows. It replaces `subscription_usage_org`, which nothing reads any more.

CREATE INDEX subscription_usage_org_credential ON hub.subscription_usage (org_id, credential_id, slot);
DROP INDEX hub.subscription_usage_org;
