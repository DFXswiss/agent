-- 0067_task_consumption: what every task has consumed (ADR-477, 02-data-model.md section 2.8).
--
-- Only new tables and one new nullable column: an older hub ignores them.
--
-- - `usage_model_counter`: the counters of `usage_counter` per session and model. The outbox item `usage` adds its
--   delta to the row of its model (the item's `model`, else the session's `model_id`) in the same transaction as
--   `usage_counter`; a delta without any model adds to no row (the summary shows that rest as "model unknown"). The
--   existing counters are taken over once with the session's model.
-- - `metric_total`: the CPU and memory of one session or work VM folded from its final 5-minute rollups, so the totals
--   of a task outlive the 90 days of `metric_rollup` and the 7 h of `metric_sample`. A rollup is final once its bucket
--   starts before the raw retention (the rollup pass replaces it no more); the pass folds the final rollups after
--   `metric_rollup_cursor.folded_through` and moves that column, in its one transaction. Per entity: the samples, the
--   seconds they cover (15 s per sample, at most 300 s per bucket), the integral of the CPU (core seconds) and of the
--   memory (byte seconds) with the seconds each was measured, the peaks, the first and the last bucket. A work VM
--   belongs to the session of its newest sample (`metric_sample.session_id`), a session to itself; the task is the
--   session's task. NULL integral: never measured (not 0).
-- - `metric_rollup_cursor.folded_through`: the end of what the pass folded; NULL before the first fold, which then
--   folds every rollup still kept (up to 90 days back).

CREATE TABLE hub.usage_model_counter (
  session_id         uuid   NOT NULL,
  model_id           text   NOT NULL CHECK (char_length(model_id) BETWEEN 1 AND 200),
  requests           bigint NOT NULL DEFAULT 0 CHECK (requests >= 0),
  input_tokens       bigint NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
  output_tokens      bigint NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
  cache_read_tokens  bigint NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
  cache_write_tokens bigint NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0),
  thinking_tokens    bigint NOT NULL DEFAULT 0 CHECK (thinking_tokens >= 0),
  cost_micro_usd     bigint NOT NULL DEFAULT 0 CHECK (cost_micro_usd >= 0),
  PRIMARY KEY (session_id, model_id)
);

INSERT INTO hub.usage_model_counter (session_id, model_id, requests, input_tokens, output_tokens, cache_read_tokens,
                                     cache_write_tokens, thinking_tokens, cost_micro_usd)
SELECT u.session_id, s.model_id, u.requests, u.input_tokens, u.output_tokens, u.cache_read_tokens,
       u.cache_write_tokens, u.thinking_tokens, u.cost_micro_usd
FROM hub.usage_counter u JOIN hub.session s ON s.id = u.session_id
WHERE char_length(s.model_id) BETWEEN 1 AND 200;

CREATE TABLE hub.metric_total (
  entity_kind      text             NOT NULL CHECK (entity_kind IN ('session', 'workvm')),
  entity_id        text             NOT NULL,
  session_id       uuid             NOT NULL,
  task_id          uuid             NOT NULL,
  samples          bigint           NOT NULL CHECK (samples >= 1),
  measured_seconds bigint           NOT NULL CHECK (measured_seconds >= 0),
  cpu_seconds      bigint           NOT NULL CHECK (cpu_seconds >= 0),
  cpu_core_seconds double precision NULL CHECK (cpu_core_seconds >= 0),
  cpu_peak         real             NULL,
  mem_seconds      bigint           NOT NULL CHECK (mem_seconds >= 0),
  mem_byte_seconds double precision NULL CHECK (mem_byte_seconds >= 0),
  mem_peak_bytes   bigint           NULL,
  first_at         timestamptz      NOT NULL,
  last_at          timestamptz      NOT NULL,
  PRIMARY KEY (entity_kind, entity_id)
);
CREATE INDEX metric_total_task ON hub.metric_total (task_id);

ALTER TABLE hub.metric_rollup_cursor ADD COLUMN folded_through timestamptz NULL;

REVOKE ALL ON hub.usage_model_counter, hub.metric_total FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.usage_model_counter, hub.metric_total TO {writer};
