-- 0070_task_consumption: what every task has consumed (ADR-477, 02-data-model.md section 2.8).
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
--   session's task. NULL integral: never measured (not 0). `net_tx_last`: the newest egress counter (`net_tx_bytes`)
--   folded, where the egress of the next fold continues (NULL: none reported yet).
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
  net_tx_last      bigint           NULL CHECK (net_tx_last >= 0),
  PRIMARY KEY (entity_kind, entity_id)
);
CREATE INDEX metric_total_task ON hub.metric_total (task_id);

ALTER TABLE hub.metric_rollup_cursor ADD COLUMN folded_through timestamptz NULL;

-- - `market_price`: the market prices of the USD equivalent (ADR-477 section 7), one row per resource and valid-from,
--   each with its source (provider, product, region, the https address of the price list, `price_page`) and the day
--   it was read; the price in pico-USD (USD x 10^12, exact). A price applies from its
--   `valid_from` on; consumption already recorded keeps the price of its time (`reservation_counter.price_id`). The
--   first entries were read from the providers' official price lists on 2026-12-02: vCPU, memory, disk and egress of
--   Google Cloud (Iowa, us-central1), the dedicated Mac of AWS (mac2 Dedicated Host, US East (Ohio)).
-- - `reservation_counter`: the capacity a VM reserved for a session over the time it was held, from the `runtime`
--   items of the VM meter (a VM shared by several sessions is split among them), per session, VM, resource and the
--   price in force (`price_id` 0: none was). `quantity` in unit-milliseconds: vCPU-ms, MiB-ms (memory), GiB-ms (disk),
--   ms (`mac`, `held`: the time the VM was held, also when its capacity is not reported); and the network egress of a
--   session or work VM (`egress`, bytes: the increase of its `net_tx_bytes` counter), which the rollup pass adds as it
--   folds the final buckets, at the egress price in force at each bucket's start.

CREATE TABLE hub.market_price (
  id             bigint      PRIMARY KEY CHECK (id >= 1),
  resource       text        NOT NULL CHECK (resource IN ('vcpu', 'memory', 'disk', 'egress', 'mac')),
  unit           text        NOT NULL CHECK (unit IN ('vcpu_hour', 'gib_hour', 'gib_month', 'gib', 'hour')),
  price_pico_usd bigint      NOT NULL CHECK (price_pico_usd >= 0 AND price_pico_usd <= 1000000000000000),
  provider       text        NOT NULL CHECK (char_length(provider) BETWEEN 1 AND 200),
  product        text        NOT NULL CHECK (char_length(product) BETWEEN 1 AND 500),
  region         text        NOT NULL CHECK (char_length(region) BETWEEN 1 AND 200),
  price_page     text        NOT NULL CHECK (price_page ~ '^https://' AND char_length(price_page) <= 2000),
  read_on        date        NOT NULL,
  valid_from     timestamptz NOT NULL,
  created_at     timestamptz NOT NULL,
  UNIQUE (resource, valid_from),
  CHECK ((resource, unit) IN (('vcpu', 'vcpu_hour'), ('memory', 'gib_hour'), ('disk', 'gib_month'), ('egress', 'gib'),
                              ('mac', 'hour')))
);

-- the prices in pico-USD (USD x 10^12, exact): vCPU 0.02290217, memory 0.003069707, disk 0.10, egress 0.12, Mac 0.65
INSERT INTO hub.market_price (id, resource, unit, price_pico_usd, provider, product, region, price_page, read_on,
                              valid_from, created_at)
VALUES (1, 'vcpu', 'vcpu_hour', 22902170000, 'Google Cloud', 'Compute Engine E2 custom machine type, on-demand',
        'Iowa (us-central1)', 'https://cloud.google.com/compute/vm-instance-pricing', '2026-12-02',
        '2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z'),
       (2, 'memory', 'gib_hour', 3069707000, 'Google Cloud', 'Compute Engine E2 custom machine type, on-demand',
        'Iowa (us-central1)', 'https://cloud.google.com/compute/vm-instance-pricing', '2026-12-02',
        '2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z'),
       (3, 'disk', 'gib_month', 100000000000, 'Google Cloud',
        'Compute Engine Persistent Disk, balanced provisioned space', 'Iowa (us-central1)',
        'https://cloud.google.com/compute/disks-image-pricing', '2026-12-02', '2026-12-02T00:00:00Z',
        '2026-12-02T00:00:00Z'),
       (4, 'egress', 'gib', 120000000000, 'Google Cloud',
        'Network data transfer out, Premium Tier, to North America, 1 GiB to 1,024 GiB per month',
        'Iowa (us-central1)', 'https://cloud.google.com/vpc/network-pricing', '2026-12-02',
        '2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z'),
       (5, 'mac', 'hour', 650000000000, 'Amazon Web Services', 'EC2 Mac Dedicated Host mac2 (M1, 16 GiB), on-demand',
        'US East (Ohio)', 'https://aws.amazon.com/ec2/dedicated-hosts/pricing/', '2026-12-02',
        '2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z');

CREATE TABLE hub.reservation_counter (
  session_id uuid   NOT NULL,
  vm_id      text   NOT NULL CHECK (char_length(vm_id) BETWEEN 1 AND 63),
  vm_kind    text   NOT NULL CHECK (vm_kind IN ('session', 'work', 'ci', 'mac')),
  resource   text   NOT NULL CHECK (resource IN ('held', 'vcpu', 'memory', 'disk', 'mac', 'egress')),
  price_id   bigint NOT NULL CHECK (price_id >= 0),
  quantity   bigint NOT NULL DEFAULT 0 CHECK (quantity >= 0),
  PRIMARY KEY (session_id, vm_id, resource, price_id)
);

REVOKE ALL ON hub.usage_model_counter, hub.metric_total, hub.market_price, hub.reservation_counter FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.usage_model_counter, hub.metric_total, hub.reservation_counter TO {writer};
GRANT SELECT, INSERT ON hub.market_price TO {writer};
