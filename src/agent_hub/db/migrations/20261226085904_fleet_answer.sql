-- 20261226085904_fleet_answer: the platform overview built outside the request and stored with the time it was built for
--
-- `GET /v1/platform/fleet` answers every device and VM of the platform with its newest sample: at a large fleet no
-- request can read and write that within 100 ms (ADR-1191). The hub builds the answer outside the request and stores
-- it here, with the hub time it was built for; a request reads the stored answer and never waits for a build
-- (ADR-1191 section 4, `agent_hub.platform.fleet_store`).
--
-- One row (`id` 1), written by the first reader's builder (no row: the answer was never built):
-- - `built_at`, `overview`, `checks`, `marks`: the newest answer built - the hub time it was built for, the answer the
--   same for every platform admin as the hub writes it (JSON, without the reader's own parts), the orgs' own parts of
--   the CI checks (`ci_pulls` before it is cut for a reader) and what each listed device showed of the fields an
--   operator changes through the hub (state, pause, class); all null until the first build stored one.
-- - `began_at`: when the newest build began, by the database's clock: the next one begins at least a second later.
-- - `wanted`: a reader read since the newest build began, so the next build is due; without a reader nothing is built.
--
-- The answer is stored as it is read, without compression (`STORAGE EXTERNAL`): a request reads it whole.
--
-- IDs, times, states, sizes, samples and counts only: the operational data the answer carries (03-api.md section 4.11).

CREATE TABLE hub.fleet_answer (
  id       smallint    PRIMARY KEY CHECK (id = 1),
  began_at timestamptz NOT NULL,
  wanted   boolean     NOT NULL,
  built_at timestamptz,
  overview bytea,
  checks   jsonb,
  marks    jsonb,
  CHECK ((built_at IS NULL) = (overview IS NULL) AND (overview IS NULL) = (checks IS NULL)
    AND (checks IS NULL) = (marks IS NULL))
);
ALTER TABLE hub.fleet_answer ALTER COLUMN overview SET STORAGE EXTERNAL;
GRANT SELECT, INSERT, UPDATE ON hub.fleet_answer TO {writer};
