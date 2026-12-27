-- 20261227164741_session_access_crossed: A second-program session that runs on an organization's record keeps it under the one access walk
-- requires: 20261210100509_access_decisions
--
-- `hub.session_access.crossed` (ADR-818 section 12): the order names a subscription of the organization although the
-- crossing rules of the session's owner would not allow it now, and the session keeps exactly that subscription while it
-- stays eligible. Until the one walk of `agent_hub.models.access` a session of the second agent program took the
-- organization's record before its owner's own one and asked no crossing rule; without the mark the first decision after
-- the deployment would move every such running session whose owner holds an own record. Only this migration sets it; an
-- order for another subscription clears it (`agent_hub.models.access.RECORD`), so it ends with these sessions.
--
-- Additive: a constant default rewrites no row, and the previous hub code starts on this schema and never reads the
-- column.

ALTER TABLE hub.session_access ADD COLUMN crossed boolean NOT NULL DEFAULT false;

UPDATE hub.session_access a SET crossed = true
  FROM hub.session s
  LEFT JOIN hub.session_combination sc ON sc.session_id = s.id
  LEFT JOIN hub.task_combination c ON c.task_id = s.task_id
 WHERE s.id = a.session_id AND s.state NOT IN ('stopped', 'failed')
   AND COALESCE(sc.provider_family, c.provider_family) = 'openai'
   AND a.applied AND a.kind = 'subscription' AND a.source = 'shared' AND a.wait IS NULL;
