-- 20261227075300_milestone_ended_org: the ended milestones of no workgroup by their last change (ADR-1191)
-- requires: 20261226103700_milestone_list_indexes
-- transaction: none
--
-- The list of the ended milestones reads its page per workgroup the caller reads (`milestone_ended_wg`), so it never
-- walks over the milestones of the others; `milestone_ended_org` gives it those of the organization itself, which every
-- member reads (`agent_hub.milestones.service.list_milestones`).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.milestone_ended_org;
CREATE INDEX CONCURRENTLY milestone_ended_org ON hub.milestone (org_id, updated_at DESC, id DESC)
  WHERE wg_id IS NULL AND (reached_at IS NOT NULL OR cancelled_at IS NOT NULL);
