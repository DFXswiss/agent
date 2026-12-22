-- 20261219165512_org_access_totals: the totals of an organization's accounts and access, counted by the hub's job
-- requires: 20261219151152_browser_session_live
--
-- `GET /v1/orgs/{{org}}/access` (ADR-1811) answers the totals of every enabled current user member of the
-- organization. Counting them grows with the organization, so no request counts them (rule E-87, ADR-1191 section 4):
-- the job `orgs.access_totals` (`agent_hub.orgs.access_totals`) counts them in steps of at most 200 members and stores
-- them here, one row per organization, which the route only reads.
--
-- - `requested_at`: the newest ask of an admin's first page (renewed at most once a minute); the job counts only
--   organizations asked for in the last ten minutes;
-- - `counted_at`: the moment of the newest complete count (null before the first one), with its figures: `accounts`,
--   `admins`, `passkeys`, `removed_passkeys`, `agents`, `inactive_agents`, `sessions`, `org_devices`,
--   `platform_devices`;
-- - `run_at`, `run_after`, `run_counts`: the count that runs, its moment, the last member it counted and its sums so far
--   (null while none runs).
--
-- The row is derived from the tables it counts and replaced by the job's own steps only (class `3c`); no row is deleted,
-- and it is not exported: a restored hub counts again when an admin asks.

CREATE TABLE hub.org_access_totals (
  org_id           uuid        PRIMARY KEY,
  requested_at     timestamptz NOT NULL,
  counted_at       timestamptz NULL,
  accounts         integer     NOT NULL DEFAULT 0 CHECK (accounts >= 0),
  admins           integer     NOT NULL DEFAULT 0 CHECK (admins >= 0 AND admins <= accounts),
  passkeys         integer     NOT NULL DEFAULT 0 CHECK (passkeys >= 0),
  removed_passkeys integer     NOT NULL DEFAULT 0 CHECK (removed_passkeys >= 0),
  agents           integer     NOT NULL DEFAULT 0 CHECK (agents >= 0),
  inactive_agents  integer     NOT NULL DEFAULT 0 CHECK (inactive_agents >= 0),
  sessions         integer     NOT NULL DEFAULT 0 CHECK (sessions >= 0),
  org_devices      integer     NOT NULL DEFAULT 0 CHECK (org_devices >= 0),
  platform_devices integer     NOT NULL DEFAULT 0 CHECK (platform_devices >= 0),
  run_at           timestamptz NULL,
  run_after        uuid        NULL,
  run_counts       jsonb       NULL CHECK (jsonb_typeof(run_counts) = 'array' AND jsonb_array_length(run_counts) = 7),
  CHECK ((run_at IS NULL) = (run_after IS NULL) AND (run_at IS NULL) = (run_counts IS NULL))
);

REVOKE ALL ON hub.org_access_totals FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.org_access_totals TO {writer};
