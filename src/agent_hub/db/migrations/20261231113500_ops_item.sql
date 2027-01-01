-- 20261231113500_ops_item: the state of every item of the operations page, kept by its writers so that no request and no client computes it
--
-- KONZEPT E-101 wants what a page shows kept in the hub's database before a page asks for it (ADR-4753). One row per item
-- of the operations page: what it is (`kind`, `ref`, `name`), the state its writer found, the colour of that state, the
-- figures shown beside it, when it was measured and until when that holds. The row with the key `summary` holds the
-- number of items per colour. Every writer writes through `agent_hub.ops.store`, which keeps that row in the same
-- transaction; `GET /v1/platform/operations` reads the rows.
--
-- `kind` and `state` are bound by their form only, so a further writer adds a kind without a migration. A colour that
-- says something (green, yellow, red) needs a measurement and the end of its validity: missing data is always grey.
-- `rank` is the order "worst first", kept with the row, so no request ranks colours; a reader ranks an expired row as
-- grey (2), whatever colour its writer left.
--
-- The rows are derived from what the hub knows elsewhere: a writer overwrites its item, and removes it when the item is
-- gone (a removed device). What only a row held, whether the log store answers the hub, is kept in the audit on each
-- change (`ops.log_access`). No export carries the table; the next passes of the jobs fill it. This migration creates
-- structure only and no entry. Additive: the previous hub code starts on this schema and never reads the new table.

CREATE TABLE hub.ops_item (
  key         text        PRIMARY KEY CHECK (char_length(key) BETWEEN 1 AND 128),
  kind        text        NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{0,63}$'),
  ref         text        NULL CHECK (char_length(ref) BETWEEN 1 AND 128),
  name        text        NULL CHECK (char_length(name) BETWEEN 1 AND 200),
  state       text        NOT NULL CHECK (state ~ '^[a-z][a-z0-9_]{0,63}$'),
  colour      text        NOT NULL CHECK (colour IN ('green', 'yellow', 'red', 'grey')),
  value       jsonb       NOT NULL CHECK (jsonb_typeof(value) = 'object'),
  measured_at timestamptz NULL,
  stale_at    timestamptz NULL,
  changed_at  timestamptz NOT NULL,
  rank        smallint    NOT NULL GENERATED ALWAYS AS (
    CASE colour WHEN 'red' THEN 0 WHEN 'yellow' THEN 1 WHEN 'grey' THEN 2 ELSE 3 END
  ) STORED,
  CONSTRAINT ops_item_measured CHECK (
    colour = 'grey' OR (measured_at IS NOT NULL AND stale_at IS NOT NULL AND stale_at > measured_at)
  )
);

REVOKE ALL ON hub.ops_item FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.ops_item TO {writer};
