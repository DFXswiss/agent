-- 20261212093011_cost_hour: the computed costs per UTC hour of every session (ADR-1010 section 4), back-filled once from the existing totals
--
-- The counters of ADR-477 (`usage_counter`, `usage_model_counter`, `reservation_counter`) are running totals per
-- session without a time. From this migration on the `usage` item, the `runtime` item and the egress fold also add
-- their delta to the UTC hour it belongs to, in the same transaction as the counter they mirror
-- (`agent_hub.costs.record`). The cost monitoring (03-api.md section 4.11b) sums this table per period and bucket.
--
-- `source`: `tokens` (quantity = input + output + cache read + cache write tokens, `value_micro_usd` = the summed
-- `cost_micro_usd` deltas, `model_id` the item's model, else the session's, `''` when neither is known), `held` (ms)
-- and the priced resources of `reservation_counter` (`vcpu` vCPU-ms, `memory` MiB-ms, `disk` GiB-ms, `mac` ms,
-- `egress` bytes) with the market price in force (`price_id`, 0: none), priced at read (`prices.AMOUNT_SQL`).
-- Additive (an update only adds, 02-data-model.md section 2.10); the hub never deletes a row (E-66).
--
-- History: every session's existing totals are spread evenly over the UTC hours of its life (`created_at` to
-- `ended_at`; a running session to its usage counter's `updated_at`, else now), the remainder to the last hour, with
-- `spread` true. `hub.schema_version.applied_at` of this migration is `recorded_since` of the answers.

CREATE TABLE hub.cost_hour (
  hour            timestamptz NOT NULL CHECK (extract(epoch FROM hour) % 3600 = 0),
  session_id      uuid        NOT NULL,
  task_id         uuid        NOT NULL,
  org_id          uuid        NOT NULL,
  wg_id           uuid        NOT NULL,
  source          text        NOT NULL CHECK (source IN ('tokens', 'held', 'vcpu', 'memory', 'disk', 'mac', 'egress')),
  model_id        text        NOT NULL DEFAULT '' CHECK (char_length(model_id) <= 200),
  price_id        bigint      NOT NULL DEFAULT 0 CHECK (price_id >= 0),
  quantity        bigint      NOT NULL DEFAULT 0 CHECK (quantity >= 0),
  value_micro_usd bigint      NOT NULL DEFAULT 0 CHECK (value_micro_usd >= 0),
  spread          boolean     NOT NULL DEFAULT false,
  CHECK (source = 'tokens' OR (model_id = '' AND value_micro_usd = 0)),
  PRIMARY KEY (hour, session_id, source, model_id, price_id, spread)
);
CREATE INDEX cost_hour_org_hour ON hub.cost_hour (org_id, hour);
CREATE INDEX cost_hour_session ON hub.cost_hour (session_id);

REVOKE ALL ON hub.cost_hour FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.cost_hour TO {writer};

-- The back-fill: per session the hours of its life (`life`) and the totals to spread over them (`total`).
INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, model_id, price_id, quantity,
                           value_micro_usd, spread)
WITH life AS (
  SELECT s.id AS session_id, s.task_id, s.org_id, s.wg_id,
         to_timestamp(floor(extract(epoch FROM s.created_at) / 3600) * 3600) AS first_hour,
         to_timestamp(floor(extract(epoch FROM
           CASE WHEN e.ended > s.created_at THEN e.ended - interval '1 microsecond' ELSE s.created_at END) / 3600)
           * 3600) AS last_hour
  FROM hub.session s
  LEFT JOIN hub.usage_counter u ON u.session_id = s.id
  CROSS JOIN LATERAL (SELECT coalesce(s.ended_at, u.updated_at, now()) AS ended) e
), modelled AS (
  SELECT session_id, sum(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens) AS tokens,
         sum(cost_micro_usd) AS value
  FROM hub.usage_model_counter GROUP BY session_id
), total AS (
  SELECT m.session_id, 'tokens'::text AS source, m.model_id, 0::bigint AS price_id,
         (m.input_tokens + m.output_tokens + m.cache_read_tokens + m.cache_write_tokens)::bigint AS quantity,
         m.cost_micro_usd::bigint AS value
  FROM hub.usage_model_counter m
  UNION ALL
  SELECT u.session_id, 'tokens', '', 0,
         greatest(u.input_tokens + u.output_tokens + u.cache_read_tokens + u.cache_write_tokens
                  - coalesce(r.tokens, 0), 0)::bigint,
         greatest(u.cost_micro_usd - coalesce(r.value, 0), 0)::bigint
  FROM hub.usage_counter u LEFT JOIN modelled r ON r.session_id = u.session_id
  UNION ALL
  SELECT c.session_id, c.resource, '', c.price_id, sum(c.quantity)::bigint, 0
  FROM hub.reservation_counter c GROUP BY c.session_id, c.resource, c.price_id
), spread AS (
  SELECT h.hour, l.session_id, l.task_id, l.org_id, l.wg_id, t.source, t.model_id, t.price_id,
         CASE WHEN h.hour = l.last_hour THEN t.quantity - (n.hours - 1) * (t.quantity / n.hours)
              ELSE t.quantity / n.hours END AS quantity,
         CASE WHEN h.hour = l.last_hour THEN t.value - (n.hours - 1) * (t.value / n.hours)
              ELSE t.value / n.hours END AS value
  FROM total t
  JOIN life l ON l.session_id = t.session_id
  CROSS JOIN LATERAL (SELECT extract(epoch FROM l.last_hour - l.first_hour)::bigint / 3600 + 1 AS hours) n
  CROSS JOIN LATERAL generate_series(l.first_hour, l.last_hour, interval '1 hour') AS h(hour)
  WHERE t.quantity > 0 OR t.value > 0
)
SELECT hour, session_id, task_id, org_id, wg_id, source, model_id, price_id, quantity, value, true
FROM spread WHERE quantity > 0 OR value > 0;
