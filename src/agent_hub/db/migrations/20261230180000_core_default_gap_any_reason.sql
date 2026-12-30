-- 20261230180000_core_default_gap_any_reason: a lost push of the repository suspends the answers of the default branch's ancestry whatever the reason of its gap (ADR-695 addendum of 2026-12-30, Review 2 of #4457, point 2)
-- requires: 20261230100000_core_default_ancestry
--
-- `hub.core_default_since` of `20261230100000_core_default_ancestry` left out every gap with the reason `owner`: a
-- delivery the webhook route refused with 403 for its owner. That answer alone never shows whose delivery it was
-- (`agent_hub.automerge.mirrored`, "What the route refused"): the route gave it to a delivery whose owner it could not
-- read, a listed repository of a further installation and a transferred one among them. So a lost forced push of the
-- repository the ledger lists with that reason, and names the repository's GitHub ID, kept the owner's proofs valid.
-- No reason can hide a push here: the gap names the repository's ID or none, which is all the check needs, so the
-- function now counts every gap of a push of the repository's GitHub ID or of none, whatever its reason. The rest of
-- the function is unchanged.
--
-- Rollout: the previous hub code calls the function by the same name and signature, so it counts these gaps too from
-- this migration on; that only suspends more answers (fail closed), until a read that began a minute after the gap
-- confirms the chain. The index `gh_delivery_gap_listed_push` serves the probe as before. No row changes (E-66).

CREATE OR REPLACE FUNCTION hub.core_default_since(repo uuid) RETURNS timestamptz
  LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT CASE
    WHEN r.ancestry_read_at IS NULL OR r.ancestry_github_id IS DISTINCT FROM r.github_id
      OR r.ancestry_branch IS DISTINCT FROM r.default_branch THEN 'infinity'::timestamptz
    WHEN r.ancestry_read_at < r.ancestry_doubt_at + interval '60 seconds' THEN 'infinity'::timestamptz
    WHEN EXISTS (
      SELECT 1 FROM hub.gh_delivery_gap g
      WHERE (g.event = 'push' OR g.event IS NULL) AND g.listed_at > r.ancestry_read_at - interval '60 seconds'
        AND g.closed_by IS DISTINCT FROM 'stored'
        AND (g.repository_id IS NULL OR g.repository_id = r.github_id)
    ) THEN 'infinity'::timestamptz
    ELSE COALESCE(r.ancestry_void_at, '-infinity'::timestamptz)
  END
  FROM hub.core_repo r WHERE r.id = repo
$$;
REVOKE ALL ON FUNCTION hub.core_default_since(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_default_since(uuid) TO {writer};
