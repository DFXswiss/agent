-- 20261226115850_cost_day: the computed costs kept per UTC day, from the differences the writes of the hour rows leave
-- requires: 20261212093011_cost_hour
--
-- The cost monitoring and the AI value overview (03-api.md section 4.11b, `agent_hub.costs`) summed every row of
-- `hub.cost_hour` of a span on each request. A session with a VM writes five rows per hour: 25 sessions around the
-- clock are 276,000 rows in the longest span of 92 days, and single requests passed 100 ms at 90,000 already
-- (ADR-1191). ADR-1010 section 4a: the hub keeps the sums of whole UTC days, and a request adds the hours of the
-- span's two edges.
--
-- The write. Three statement triggers on `hub.cost_hour` only INSERT rows into `hub.cost_day_delta`: the difference a
-- statement makes, one row per hour row it changes, in the writer's transaction and for every writer - the `usage` and
-- `runtime` items, the egress fold, a correction, a deletion, the previous hub code. No writer updates or locks a
-- shared row, so two sessions never wait for each other and no lock order changes (the pattern of
-- `hub.session_open_delta`, 20261222182519_session_active_order). `amount` is the amount of the hour row rounded to
-- micro-USD as the read rounds it (`agent_hub.consumption.prices.AMOUNT_SQL`; for `tokens` the stored
-- `value_micro_usd`), so the kept sums are sums of the same whole numbers; `unpriced` is the quantity of a resource
-- without a price. A market price never changes (`hub.market_price` is append-only, a new price is a new ID), so an
-- hour row's amount changes only with its row.
--
-- The sums, written only by the job `costs.days` (`agent_hub.costs.kept`) under its advisory lock. It moves the
-- differences into them, so a reader's snapshot sees either a difference or the sums that took it in:
--
-- - `hub.cost_day`: per organization, day and type (`source`) with the back-filled hours apart (`spread`); `quantity`
--   and `amount` are 24 running sums (element k: the day's hours before hour k), so a day is cut exactly at the
--   midnight of any time zone;
-- - `hub.cost_day_task`: per organization, day and task the day's amount, quantity and unpriced quantity of every type
--   and the amount of back-filled hours (`amount_spread`), in plain columns: a request sums these rows per task;
-- - `hub.cost_day_task_hours`: beside it the 24 running sums of the amount of each type, one type after the other in
--   the order of `kept.COMPUTED`; read only for a person's course in a time zone whose midnight lies inside a UTC day;
-- - `hub.cost_day_session`, `hub.cost_day_model` and `hub.cost_day_task_model`: per organization, day and session,
--   model, or task and model the tokens and their value: the sessions for the token bases, the models of an
--   organization, and those of a person.
--
-- `hub.cost_day_org` holds the state per organization: `building` while the job sums the hour rows stored before this
-- migration - a request then reads the hour rows as before -, `ready` after it; an organization without a row had no
-- hour row here and is complete. The job then compares each day's sums with the hour rows and repairs and counts a
-- difference (`drifts`). To have an organization's sums built anew, set its row to `building` with `cursor_day` null.
--
-- `hub.sum_bigint(bigint)` adds whole numbers as `bigint`: exact, 0 without a row, an error instead of a wrong number
-- past 2^63. The built-in `sum(bigint)` builds a `numeric` per group and column, 34 instead of 9 ms for 18,400 tasks.
--
-- A restore (`agent_hub.restoring`) writes no difference: it may write the hour rows before the market prices, so it
-- marks the organization `building` and the job sums its rows. All eight tables are derived
-- (`agent_hub.storage.history` class 3c) and not exported.
--
-- Rollout. Additive only: eight new tables, an aggregate and three triggers; no row of `hub.cost_hour` changes. The
-- migration sums nothing, it only enters the organizations that have hour rows (one probe of `cost_hour_org_hour`
-- each). The triggers are created first: their lock keeps every writer out until the commit, so each hour row is
-- either there for the backfill or leaves a difference. The previous hub code runs on this schema unchanged; its
-- writes leave differences too.

CREATE AGGREGATE hub.sum_bigint(bigint) (
  SFUNC = int8pl, STYPE = bigint, INITCOND = '0', COMBINEFUNC = int8pl, PARALLEL = SAFE
);
REVOKE ALL ON FUNCTION hub.sum_bigint(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.sum_bigint(bigint) TO {writer};

CREATE TABLE hub.cost_day_delta (
  id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id     uuid        NOT NULL,
  hour       timestamptz NOT NULL,
  session_id uuid        NOT NULL,
  task_id    uuid        NOT NULL,
  source     text        NOT NULL,
  model_id   text        NOT NULL,
  spread     boolean     NOT NULL,
  quantity   bigint      NOT NULL,
  amount     bigint      NOT NULL,
  unpriced   bigint      NOT NULL
);
CREATE INDEX cost_day_delta_org_hour ON hub.cost_day_delta (org_id, hour);

CREATE TABLE hub.cost_day (
  org_id   uuid     NOT NULL,
  day      date     NOT NULL,
  source   text     NOT NULL,
  spread   boolean  NOT NULL,
  quantity bigint[] NOT NULL CHECK (cardinality(quantity) = 24),
  amount   bigint[] NOT NULL CHECK (cardinality(amount) = 24),
  unpriced bigint   NOT NULL,
  PRIMARY KEY (org_id, day, source, spread)
);

CREATE TABLE hub.cost_day_task (
  org_id          uuid   NOT NULL,
  day             date   NOT NULL,
  task_id         uuid   NOT NULL,
  amount_tokens   bigint NOT NULL,
  amount_vcpu     bigint NOT NULL,
  amount_memory   bigint NOT NULL,
  amount_disk     bigint NOT NULL,
  amount_mac      bigint NOT NULL,
  amount_egress   bigint NOT NULL,
  quantity_tokens bigint NOT NULL,
  quantity_vcpu   bigint NOT NULL,
  quantity_memory bigint NOT NULL,
  quantity_disk   bigint NOT NULL,
  quantity_mac    bigint NOT NULL,
  quantity_egress bigint NOT NULL,
  quantity_held   bigint NOT NULL,
  unpriced_vcpu   bigint NOT NULL,
  unpriced_memory bigint NOT NULL,
  unpriced_disk   bigint NOT NULL,
  unpriced_mac    bigint NOT NULL,
  unpriced_egress bigint NOT NULL,
  amount_spread   bigint NOT NULL,
  PRIMARY KEY (org_id, day, task_id)
);

CREATE TABLE hub.cost_day_task_hours (
  org_id  uuid     NOT NULL,
  day     date     NOT NULL,
  task_id uuid     NOT NULL,
  amount  bigint[] NOT NULL CHECK (cardinality(amount) = 144),
  PRIMARY KEY (org_id, day, task_id)
);

CREATE TABLE hub.cost_day_session (
  org_id     uuid   NOT NULL,
  day        date   NOT NULL,
  session_id uuid   NOT NULL,
  tokens     bigint NOT NULL,
  value      bigint NOT NULL,
  PRIMARY KEY (org_id, day, session_id)
);

CREATE TABLE hub.cost_day_model (
  org_id   uuid   NOT NULL,
  day      date   NOT NULL,
  model_id text   NOT NULL,
  tokens   bigint NOT NULL,
  value    bigint NOT NULL,
  PRIMARY KEY (org_id, day, model_id)
);

CREATE TABLE hub.cost_day_task_model (
  org_id   uuid   NOT NULL,
  day      date   NOT NULL,
  task_id  uuid   NOT NULL,
  model_id text   NOT NULL,
  tokens   bigint NOT NULL,
  value    bigint NOT NULL,
  PRIMARY KEY (org_id, day, task_id, model_id)
);

CREATE TABLE hub.cost_day_org (
  org_id     uuid        PRIMARY KEY,
  state      text        NOT NULL CHECK (state IN ('building', 'ready')),
  cursor_day date        NULL,
  ready_at   timestamptz NULL,
  checked_at timestamptz NULL,
  drifts     integer     NOT NULL DEFAULT 0 CHECK (drifts >= 0),
  drift_at   timestamptz NULL
);

CREATE FUNCTION hub.cost_day_delta() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  gone hub.cost_hour[];
  come hub.cost_hour[];
BEGIN
  IF TG_OP <> 'INSERT' THEN
    SELECT array_agg(ROW(o.*)::hub.cost_hour) INTO gone FROM before_rows o;
  END IF;
  IF TG_OP <> 'DELETE' THEN
    SELECT array_agg(ROW(n.*)::hub.cost_hour) INTO come FROM after_rows n;
  END IF;
  IF gone IS NULL AND come IS NULL THEN
    RETURN NULL;  -- an upsert fires the triggers of INSERT and of UPDATE, one of them mostly without a row
  END IF;
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    INSERT INTO hub.cost_day_org (org_id, state)
      SELECT DISTINCT c.org_id, 'building' FROM unnest(gone || come) AS c ORDER BY 1
      ON CONFLICT (org_id) DO UPDATE SET state = 'building', cursor_day = NULL;
    RETURN NULL;
  END IF;
  INSERT INTO hub.cost_day_delta
      (org_id, hour, session_id, task_id, source, model_id, spread, quantity, amount, unpriced)
    SELECT r.org_id, r.hour, r.session_id, r.task_id, r.source, r.model_id, r.spread,
           sum(r.sign * r.quantity), sum(r.sign * coalesce(r.amount, 0)),
           sum(r.sign * CASE WHEN r.amount IS NULL THEN r.quantity ELSE 0 END)
    FROM (
      SELECT x.sign, c.org_id, c.hour, c.session_id, c.task_id, c.source, c.model_id, c.spread, c.quantity,
             CASE WHEN c.source = 'tokens' THEN c.value_micro_usd WHEN c.source = 'held' THEN 0
                  ELSE round(c.quantity::numeric * p.price_pico_usd / (1000000::numeric * (CASE c.source
                    WHEN 'vcpu' THEN 3600000 WHEN 'memory' THEN 3686400000 WHEN 'disk' THEN 2628000000
                    WHEN 'mac' THEN 3600000 WHEN 'egress' THEN 1073741824 END)))::bigint END AS amount
      FROM (VALUES (-1, gone), (1, come)) AS x(sign, changed) CROSS JOIN LATERAL unnest(x.changed) AS c
      LEFT JOIN hub.market_price p ON p.id = c.price_id
    ) r
    GROUP BY 1, 2, 3, 4, 5, 6, 7
    HAVING sum(r.sign * r.quantity) <> 0 OR sum(r.sign * coalesce(r.amount, 0)) <> 0
        OR sum(r.sign * CASE WHEN r.amount IS NULL THEN r.quantity ELSE 0 END) <> 0;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.cost_day_delta() FROM PUBLIC;
CREATE TRIGGER cost_hour_day_delta AFTER INSERT ON hub.cost_hour
  REFERENCING NEW TABLE AS after_rows FOR EACH STATEMENT EXECUTE FUNCTION hub.cost_day_delta();
CREATE TRIGGER cost_hour_day_delta_change AFTER UPDATE ON hub.cost_hour
  REFERENCING OLD TABLE AS before_rows NEW TABLE AS after_rows FOR EACH STATEMENT
  EXECUTE FUNCTION hub.cost_day_delta();
CREATE TRIGGER cost_hour_day_delta_delete AFTER DELETE ON hub.cost_hour
  REFERENCING OLD TABLE AS before_rows FOR EACH STATEMENT EXECUTE FUNCTION hub.cost_day_delta();
ALTER TABLE hub.cost_hour ENABLE ALWAYS TRIGGER cost_hour_day_delta;
ALTER TABLE hub.cost_hour ENABLE ALWAYS TRIGGER cost_hour_day_delta_change;
ALTER TABLE hub.cost_hour ENABLE ALWAYS TRIGGER cost_hour_day_delta_delete;

INSERT INTO hub.cost_day_org (org_id, state)
  SELECT o.id, 'building' FROM hub.org o WHERE EXISTS (SELECT 1 FROM hub.cost_hour c WHERE c.org_id = o.id);

REVOKE ALL ON hub.cost_day_delta, hub.cost_day, hub.cost_day_task, hub.cost_day_task_hours, hub.cost_day_session,
  hub.cost_day_model, hub.cost_day_task_model, hub.cost_day_org FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.cost_day_delta TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.cost_day, hub.cost_day_task, hub.cost_day_task_hours, hub.cost_day_session,
  hub.cost_day_model, hub.cost_day_task_model, hub.cost_day_org TO {writer};
