-- 20270102104500_cache_usage: the prompt cache measurement of every session per hour, model, gap, change of the subscription and cache lifetime
--
-- To compare the two lifetimes a prompt cache entry can be asked for, the platform has to know how the cache behaves
-- after pauses of different length. The guest gateway classifies every model request its provider accepted (contract
-- change CACHE-LIFETIME), the runner carries the classes on the `usage` item (`cache`), and every such item adds its
-- rows here, in the transaction of its counters (`agent_hub.subscriptions.outbox.record_usage`,
-- `agent_hub.subscriptions.cache`):
--
-- - `session_id`, `org_id`, `task_id`: the session, its organization and its task (a session never moves);
-- - `slot`: the full UTC hour of the request time (`at`, never after the receive time);
-- - `model_id`: the model of the request (the item's, else the session's; '' when neither is known);
-- - `gap`: the time from the sending of the session's previous accepted request of the same model (the previous one
--   below as well) to the sending of this one: `first` (none before it that the gateway remembers), `lt5m` (under 5 minutes), `5m_60m` (5 to 60 minutes), `gt60m`;
-- - `changed`: whether another subscription record served the request than the previous one: `yes`, `no`, or
--   `unknown` (a first request, or a request whose record the gateway could not name);
-- - `ttl`: the cache lifetime the request asked for: `none` (no cache mark), `5m`, `1h` or `mixed`;
-- - the counts: the requests, the tokens read from the cache, the tokens written to it, and of those the ones the
--   provider reported as written for 5 minutes and for 1 hour (both 0 where it reports no split).
--
-- The rows are a measurement beside the billing: no charge, no limit and no counter of another table reads them.
-- Additive (an update only adds, 02-data-model.md section 2.10), never deleted (KONZEPT E-66). The primary key serves
-- the read of one session (`GET /v1/sessions/{{session}}/cache`), the index (`org_id`, `slot`) the read of one
-- organization over a span of at most seven days (`GET /v1/orgs/{{org}}/usage/cache`). An hour, not the five-minute
-- slot of `hub.token_usage`: a span holds a twelfth of the rows, and no reader needs a finer time.
-- The previous hub code neither reads nor needs the table.

CREATE TABLE hub.cache_usage (
  session_id            uuid        NOT NULL,
  slot                  timestamptz NOT NULL CHECK (extract(epoch FROM slot)::bigint % 3600 = 0),
  model_id              text        NOT NULL DEFAULT '' CHECK (char_length(model_id) <= 200),
  gap                   text        NOT NULL CHECK (gap IN ('first', 'lt5m', '5m_60m', 'gt60m')),
  changed               text        NOT NULL CHECK (changed IN ('yes', 'no', 'unknown')),
  ttl                   text        NOT NULL CHECK (ttl IN ('none', '5m', '1h', 'mixed')),
  org_id                uuid        NOT NULL,
  task_id               uuid        NOT NULL,
  requests              bigint      NOT NULL DEFAULT 0 CHECK (requests >= 0),
  cache_read_tokens     bigint      NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
  cache_write_tokens    bigint      NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0),
  cache_write_5m_tokens bigint      NOT NULL DEFAULT 0 CHECK (cache_write_5m_tokens >= 0),
  cache_write_1h_tokens bigint      NOT NULL DEFAULT 0 CHECK (cache_write_1h_tokens >= 0),
  PRIMARY KEY (session_id, slot, model_id, gap, changed, ttl)
);
CREATE INDEX cache_usage_org ON hub.cache_usage (org_id, slot);

REVOKE ALL ON hub.cache_usage FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.cache_usage TO {writer};
