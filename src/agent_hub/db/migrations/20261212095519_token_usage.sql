-- 20261212095519_token_usage: the tokens of every session per five-minute slot, person and access kind (ADR-896 section 8)
--
-- `hub.subscription_usage` (`0042_subscription_usage`) keeps only the requests a Claude subscription record served,
-- and only when the record may serve the session; the use through an API key, the platform's model access, an
-- operator token file or a record the hub does not keep has no time anywhere (`usage_counter` and
-- `usage_model_counter` are totals per session). The bar chart "Token use per hour" of a workspace counts every session
-- of the organization on any access (ADR-896 section 8), so every `usage` item now adds its delta here as well, in the
-- transaction of its counters (`agent_hub.subscriptions.outbox.record_usage`):
--
-- - `slot`: the five-minute slot of the request time (`at`, never after the receive time), as `subscription_usage`;
-- - `session_id`, `org_id`: the session and its organization (a session never moves);
-- - `user_id`: the person the tokens belong to - the item's `triggered_by` when that person wrote a prompt of the task,
--   else the session's owner (the rule of `subscription_usage`);
-- - `access`: whose model access served the request (`agent_hub.subscriptions.tokens.ACCESS`): `pool` (the operator's
--   subscriptions and token files), `shared` (a member's subscription shared with the organization), `own_subscription`
--   (the person's own subscription), `own_key` (a member's API key), `platform` (the platform's model access) or `unknown`
--   (an older runner that names nothing);
-- - `model_id`: the model of the request (the item's, else the session's; '' when neither is known);
-- - the counts: requests, the four token counts and the `cost_micro_usd` delta.
--
-- Additive (an update only adds, 02-data-model.md section 2.10), never deleted (KONZEPT E-66). The index (`org_id`,
-- `slot`) serves the read of one organization over a span (`GET /v1/orgs/{{org}}/usage/hours`).
--
-- History: the rows of `subscription_usage` are taken over once, slot by slot (`cost_micro_usd` 0, the model the
-- session's), so the chart keeps the subscriptions' past; the use on any other access is counted from this migration on.
-- The counts of the history are exact; its access kind is not: it follows the rule of `tokens.RECORD` (the pool, then
-- the primary record of the session's owner, else a shared record) with the release state at migration time, which
-- may differ from the state at the time of the use.

CREATE TABLE hub.token_usage (
  slot               timestamptz NOT NULL CHECK (extract(epoch FROM slot)::bigint % 300 = 0),
  session_id         uuid        NOT NULL,
  org_id             uuid        NOT NULL,
  user_id            uuid        NOT NULL,
  access             text        NOT NULL
                                 CHECK (access IN ('pool', 'shared', 'own_subscription', 'own_key', 'platform', 'unknown')),
  model_id           text        NOT NULL DEFAULT '' CHECK (char_length(model_id) <= 200),
  requests           bigint      NOT NULL DEFAULT 0 CHECK (requests >= 0),
  input_tokens       bigint      NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
  output_tokens      bigint      NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
  cache_read_tokens  bigint      NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
  cache_write_tokens bigint      NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0),
  cost_micro_usd     bigint      NOT NULL DEFAULT 0 CHECK (cost_micro_usd >= 0),
  PRIMARY KEY (slot, session_id, user_id, access, model_id)
);
CREATE INDEX token_usage_org ON hub.token_usage (org_id, slot);

INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, model_id, requests, input_tokens,
                             output_tokens, cache_read_tokens, cache_write_tokens)
SELECT u.slot, u.session_id, u.org_id, u.user_id,
       CASE WHEN COALESCE(m.pool, false) THEN 'pool'
            WHEN c.is_primary AND c.owner_id = s.owner_id THEN 'own_subscription' ELSE 'shared' END,
       CASE WHEN char_length(COALESCE(s.model_id, '')) <= 200 THEN COALESCE(s.model_id, '') ELSE '' END,
       sum(u.requests), sum(u.input_tokens), sum(u.output_tokens), sum(u.cache_read_tokens), sum(u.cache_write_tokens)
FROM hub.subscription_usage u
JOIN hub.credential c ON c.id = u.credential_id
LEFT JOIN hub.subscription_use m ON m.credential_id = u.credential_id
LEFT JOIN hub.session s ON s.id = u.session_id
GROUP BY 1, 2, 3, 4, 5, 6;

REVOKE ALL ON hub.token_usage FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.token_usage TO {writer};
