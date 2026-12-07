-- 0084_audit_time_window: indexes for the time window of the audit lists (rule E-58, `agent_hub.audit.period`).
--
-- `GET /v1/orgs/{{org}}/audit` and `GET /v1/me/audit` take `from`/`to` (`since <= at < before`). The existing indexes
-- order by `seq`, so a narrow window in the past walked every newer row of the org or user. These indexes find the
-- rows of a period directly: the org audit by `(org_id, at)`, the account audit by the user's rows without an org
-- `(actor_id, at)` and by the rows of the user's agents `(agent_id, at)`.
--
-- Every change is additive. The previous hub code starts on this schema and ignores the indexes.

CREATE INDEX audit_org_at ON hub.audit (org_id, at) WHERE org_id IS NOT NULL;
CREATE INDEX audit_actor_at ON hub.audit (actor_id, at) WHERE actor_id IS NOT NULL AND org_id IS NULL;
CREATE INDEX audit_agent_at ON hub.audit (agent_id, at) WHERE agent_id IS NOT NULL;
