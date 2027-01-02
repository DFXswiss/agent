-- 20270102023000_creation_links_again: the refused links of created pull requests are sent once more
-- requires: 0070_adopted_pr_links
--
-- A hub that links an adoption at once refused the link of the session that created the pull request while the creation's
-- involvement row was still on its way (contracts/changes/PR-LINK-CREATOR.md). The row gave the session that link
-- afterwards, but a runner from before `contexts.store.link_again` kept the refusal for good, so the outcomes of the pull
-- request never reached the hub. Each refused link of a creation whose row the hub has goes back to `pending` once: the
-- hub answers the session its own link, or gives it the one an adoption still holds; any other link stays refused.
UPDATE runner.context_pr_link l
SET state = 'pending', attempts = 0, next_at = NULL, updated_at = now()
FROM runner.operation o, runner.context_pr_involvement i
WHERE o.id = l.operation_id
  AND i.operation_id = l.operation_id
  AND l.state = 'refused'
  AND i.state = 'done'
  AND o.type = 'github.create_pull_request'
  AND (o.result->'existing') IS DISTINCT FROM 'true'::jsonb;
