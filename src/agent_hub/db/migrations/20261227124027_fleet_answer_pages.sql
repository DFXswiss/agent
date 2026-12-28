-- 20261227124027_fleet_answer_pages: The index of the stored fleet answer, so that a page reads only its rows (ADR-1191)
-- requires: 20261226202027_fleet_answer_lz4
--
-- A page of `GET /v1/platform/fleet` (`limit`, `part`) cut and sorted the stored answer in the request: the first one after
-- each build took up to 181 ms at 10,000 devices and 10,000 VMs. The build now prepares the index of the answer - where
-- each row begins, every order, what the filters compare - and stores it here in the same statement
-- (`agent_hub.platform.fleet_pages.prepared`, `agent_hub.platform.fleet_store.STORE_SQL`).
--
-- - `pages`: the index, with the orgs' own parts of the CI checks (`checks`) as a reader gets them.
-- - `pages_of`: the number (`seq`) of the answer the index belongs to. The previous hub code neither reads nor writes the
--   two: a build of it leaves the index of an older answer here, which the reader sees by the number and does not use.
--
-- Both null until the first build of this release.
-- Compressed as the answer is (`20261226202027_fleet_answer_lz4`). IDs, places, states and host names of the answer only.

ALTER TABLE hub.fleet_answer
  ADD COLUMN pages bytea,
  ADD COLUMN pages_of bigint,
  ADD CONSTRAINT fleet_answer_pages CHECK ((pages IS NULL) = (pages_of IS NULL));

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_settings WHERE name = 'default_toast_compression' AND 'lz4' = ANY(enumvals))
  THEN
    ALTER TABLE hub.fleet_answer ALTER COLUMN pages SET COMPRESSION lz4;
  END IF;
END
$$;
