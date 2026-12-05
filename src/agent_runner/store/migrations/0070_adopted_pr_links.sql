-- Pull requests a session adopted instead of creating them (`github.create_pull_request` found one open already,
-- `result.existing`) are sealed as adopted at the hub since CI-02 (04-crypto.md section 4.11a), so the CI controller
-- of another device never takes the session for their creator (decision D-12, spec 16 section 18.6). Links this
-- device registered before were sealed as created. Their registrations go back to `pending` once, so
-- `contexts.prlinks` registers them again with the adopted mark; the hub replaces the body of a replay by the same
-- session and task (`agent_hub.contexts.store.link_pr`). Epoch and tag stay; a refused registration stays refused.
UPDATE runner.context_pr_link l
SET state = 'pending', attempts = 0, next_at = NULL, updated_at = now()
FROM runner.operation o
WHERE o.id = l.operation_id
  AND l.state = 'done'
  AND o.type = 'github.create_pull_request'
  AND (o.result->'existing') IS NOT DISTINCT FROM 'true'::jsonb;
