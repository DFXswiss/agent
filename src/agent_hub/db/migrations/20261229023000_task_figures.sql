-- 20261229023000_task_figures: the consumption figures of each task in one row, in the orders a task list has
-- requires: 0070_task_consumption
--
-- `GET /v1/workgroups/{{wg}}/tasks?order=tokens|value|core_time|memory_peak|runtime|equivalent` (ADR-477 section 4)
-- added up the usage, rollups, reservations and sessions of every task of the workgroup for one page: 1.6 to 2.6 s at
-- 100,000 tasks (ADR-1191). `hub.task_figure` holds these six figures per task, and one index per order holds the
-- tasks of a workgroup in it, so a page reads its own rows alone (KONZEPT E-101).
--
-- A new task gets its row from the trigger of `hub.task` (nothing consumed; `core_ms` and `memory_peak_bytes` null:
-- never measured, ordered last as -1). The job `consumption.task_figures` (`agent_hub.consumption.figures`) computes
-- the figures of the tasks at work every 30 s and walks over all others.
--
-- The table is derived (`agent_hub.storage.history` class 3c), no export carries it: a restore inserts the tasks, the
-- trigger their rows, and the job's walk fills them.
--
-- Back-fill: the figures of every stored task without the rollups not folded yet, which the job's first passes add. The
-- hub is stopped while it migrates, so no request waits for it. The previous hub code runs on this schema unchanged.

CREATE TABLE hub.task_figure (
  task_id              uuid   PRIMARY KEY REFERENCES hub.task (id) ON DELETE CASCADE,
  wg_id                uuid   NOT NULL,
  tokens               bigint NOT NULL DEFAULT 0,
  value_micro_usd      bigint NOT NULL DEFAULT 0,
  core_ms              bigint NULL,
  memory_peak_bytes    bigint NULL,
  runtime_ms           bigint NOT NULL DEFAULT 0,
  equivalent_micro_usd bigint NOT NULL DEFAULT 0
);

INSERT INTO hub.task_figure (task_id, wg_id, tokens, value_micro_usd, core_ms, memory_peak_bytes, runtime_ms,
    equivalent_micro_usd)
  SELECT t.id, t.wg_id, COALESCE(s.tokens, 0), COALESCE(s.value, 0), k.core_ms, k.memory_peak,
    COALESCE(s.runtime_ms, 0), COALESCE(s.value, 0) + COALESCE(c.amount, 0)
  FROM hub.task t
  LEFT JOIN (SELECT x.task_id,
      sum(u.input_tokens + u.output_tokens + u.cache_read_tokens + u.cache_write_tokens) AS tokens,
      sum(u.cost_micro_usd) AS value,
      sum(floor(greatest(extract(epoch FROM COALESCE(x.ended_at, now()) - x.created_at), 0) * 1000)) AS runtime_ms
    FROM hub.session x LEFT JOIN hub.usage_counter u ON u.session_id = x.id GROUP BY 1) s ON s.task_id = t.id
  LEFT JOIN (SELECT m.task_id, round(1000 * sum(m.cpu_core_seconds))::bigint AS core_ms,
      max(m.mem_peak_bytes) AS memory_peak FROM hub.metric_total m GROUP BY 1) k ON k.task_id = t.id
  LEFT JOIN (SELECT x.task_id, sum(round(r.quantity::numeric * p.price_pico_usd / (1000000::numeric * (CASE r.resource
      WHEN 'vcpu' THEN 3600000 WHEN 'memory' THEN 3686400000 WHEN 'disk' THEN 2628000000 WHEN 'mac' THEN 3600000
      WHEN 'egress' THEN 1073741824 END)))::bigint) AS amount
    FROM hub.reservation_counter r JOIN hub.session x ON x.id = r.session_id
    JOIN hub.market_price p ON p.id = r.price_id GROUP BY 1) c ON c.task_id = t.id;

CREATE INDEX task_figure_tokens ON hub.task_figure (wg_id, tokens DESC, task_id DESC);
CREATE INDEX task_figure_value ON hub.task_figure (wg_id, value_micro_usd DESC, task_id DESC);
CREATE INDEX task_figure_core ON hub.task_figure (wg_id, (COALESCE(core_ms, -1)) DESC, task_id DESC);
CREATE INDEX task_figure_memory ON hub.task_figure (wg_id, (COALESCE(memory_peak_bytes, -1)) DESC, task_id DESC);
CREATE INDEX task_figure_runtime ON hub.task_figure (wg_id, runtime_ms DESC, task_id DESC);
CREATE INDEX task_figure_equivalent ON hub.task_figure (wg_id, equivalent_micro_usd DESC, task_id DESC);

-- A task never changes its workgroup; its row goes with it (the foreign key).
CREATE FUNCTION hub.task_figure_task() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.task_figure (task_id, wg_id) VALUES (NEW.id, NEW.wg_id);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.task_figure_task() FROM PUBLIC;
CREATE TRIGGER task_figure_task AFTER INSERT ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.task_figure_task();
ALTER TABLE hub.task ENABLE ALWAYS TRIGGER task_figure_task;

REVOKE ALL ON hub.task_figure FROM PUBLIC;
GRANT SELECT, UPDATE ON hub.task_figure TO {writer};
