-- 20261231121540_ops_sources: the operations sources a platform operator registers and the newest result of each (ADR-4755)
-- requires: 20261210092540_row_history
--
-- - `ops_source`: one row per hub environment (`hub_env`, with its public https origin) or live tests of the platform
--   (`live_tests`, without one) that a platform operator registered with `POST /v1/platform/ops-sources`. Which sources
--   exist is data only: this migration creates the structure and enters no row. The report token is answered once, the
--   hub keeps its SHA-256. Retiring sets `retired_at` once; the name is free again for another live source.
-- - `ops_report`: the newest result per source and kind, entered grey with its source, so a result that never came is
--   shown as missing. `colour` is stored with the time it counts until (`stale_at`); any colour but grey needs that time,
--   and the job `ops.probe` turns a row whose time has passed grey.
--
-- The hub deletes no row (rule E-66): the grants hold no DELETE. `hub.keep_row()` keeps every replaced state, colour and
-- value of a result, of a `host` only a change of state, since its next report carries the figures again; the history is
-- selected by the ID of the source, which is no device's, so no organization's export carries it. Additive: the previous
-- hub code neither reads nor writes the new tables.

CREATE TABLE hub.ops_source (
  id            uuid        PRIMARY KEY,
  kind          text        NOT NULL CHECK (kind IN ('hub_env', 'live_tests')),
  name          text        NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
  origin        text        CHECK (origin LIKE 'https://%' AND octet_length(origin) <= 267),
  token_sha256  bytea       NOT NULL CHECK (octet_length(token_sha256) = 32),
  created_by    uuid        NOT NULL,
  created_at    timestamptz NOT NULL,
  retired_at    timestamptz CHECK (retired_at >= created_at),
  CONSTRAINT ops_source_token UNIQUE (token_sha256),
  CONSTRAINT ops_source_origin CHECK ((kind = 'hub_env') = (origin IS NOT NULL))
);
CREATE UNIQUE INDEX ops_source_live_name ON hub.ops_source (name) WHERE retired_at IS NULL;

CREATE TABLE hub.ops_report (
  source_id    uuid        NOT NULL REFERENCES hub.ops_source (id),
  kind         text        NOT NULL CHECK (kind IN ('hub', 'postgres', 'tunnel', 'backup', 'host', 'log_access',
                                                     'live_tests')),
  state        text        NOT NULL CHECK (state ~ '^[a-z_]{1,32}$'),
  colour       text        NOT NULL CHECK (colour IN ('green', 'yellow', 'red', 'grey')),
  value        jsonb       NOT NULL CHECK (jsonb_typeof(value) = 'object'),
  measured_at  timestamptz,
  received_at  timestamptz,
  stale_at     timestamptz,
  changed_at   timestamptz NOT NULL,
  PRIMARY KEY (source_id, kind),
  CONSTRAINT ops_report_colour_in_time CHECK (colour = 'grey' OR stale_at IS NOT NULL),
  CONSTRAINT ops_report_measured CHECK ((measured_at IS NULL) = (received_at IS NULL)
                                        AND (measured_at IS NULL) = (stale_at IS NULL))
);

CREATE TRIGGER ops_report_history AFTER UPDATE ON hub.ops_report
  FOR EACH ROW WHEN (OLD.kind <> 'host')
  EXECUTE FUNCTION hub.keep_row('device', 'source_id', 'source_id,kind', '', 'state,colour,value', '');
CREATE TRIGGER ops_report_history_host AFTER UPDATE ON hub.ops_report
  FOR EACH ROW WHEN (OLD.kind = 'host')
  EXECUTE FUNCTION hub.keep_row('device', 'source_id', 'source_id,kind', '', 'state,colour', '');

REVOKE ALL ON hub.ops_source, hub.ops_report FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.ops_source, hub.ops_report TO {writer};
