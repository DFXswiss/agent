-- 20261215151724_audit_verify: the stored verification of the audit chain, moved by the job audit.verify (ADR-1191 section 4)
--
-- `GET /v1/orgs/{{org}}/audit/verify` recomputed every hash of the chain per request (about 19 s at a million rows,
-- the chain of production holds about 11.8 million), against rule E-87. The job `audit.verify`
-- (`agent_hub.audit.verification`) now verifies the chain in bounded steps and stores how far it came in the one row of
-- `hub.audit_verify`, which the route only reads:
--
-- - `seq`, `hash`: the tail, the last row verified (every row up to it verifies and links from `seq` 1 on);
--   `broken_seq` the row after it that does not verify (or is missing), null while none was found;
-- - `checked_at`: the time of the job's newest step;
-- - `sweep_started_at`, `sweep_seq`, `sweep_hash`, `sweep_broken_seq`: the current verification of every row again
--   from `seq` 1 up to the tail (the sweep), how far it came and the row a sweep found that does not verify (kept by
--   the next sweep until it verified past that row);
-- - `swept_started_at`, `swept_seq`: the start of the newest sweep that reached the tail and the row it reached.
--
-- The row is derived from `hub.audit` and replaced by the job's own steps only (class `cursor`); the job's first step
-- writes it (no row: the job has not started). It is hub-wide state and not exported, so a restored hub verifies its
-- chain again from the start. No row of `hub.audit` changes.

CREATE TABLE hub.audit_verify (
  id               smallint    PRIMARY KEY CHECK (id = 1),
  seq              bigint      NOT NULL CHECK (seq >= 0),
  hash             text        NULL CHECK (hash ~ '^[0-9a-f]{{64}}$'),
  broken_seq       bigint      NULL CHECK (broken_seq > seq),
  checked_at       timestamptz NOT NULL,
  sweep_started_at timestamptz NULL,
  sweep_seq        bigint      NOT NULL CHECK (sweep_seq >= 0),
  sweep_hash       text        NULL CHECK (sweep_hash ~ '^[0-9a-f]{{64}}$'),
  sweep_broken_seq bigint      NULL CHECK (sweep_broken_seq > sweep_seq),
  swept_started_at timestamptz NULL,
  swept_seq        bigint      NULL CHECK (swept_seq >= 1),
  CHECK ((seq = 0) = (hash IS NULL)),
  CHECK ((sweep_seq = 0) = (sweep_hash IS NULL)),
  CHECK ((swept_started_at IS NULL) = (swept_seq IS NULL))
);

REVOKE ALL ON hub.audit_verify FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.audit_verify TO {writer};
