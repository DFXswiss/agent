-- 20261224232700_pr_link_root: The links of one pull request by one key, their oldest link (ADR-1191)
-- transaction: none
--
-- The links of one pull request in a workgroup are marked with their oldest link (`same_epoch`, `same_tag`), and the
-- open list and its figures ask for each open link whether another link of its pull request stands for it
-- (`agent_hub.contexts.same.counted`). That was the oldest link's own key or the key of a mark, two keys joined with
-- OR. While the table had no statistics, the planner expected one open link and compared every open link with every
-- other one. `pr_link_root` holds both as one key: the link a link is marked with, else the link itself.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.pr_link while it reads it and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_link_root;
CREATE INDEX CONCURRENTLY pr_link_root
  ON hub.pr_link (wg_id, (coalesce(same_epoch, epoch)), (coalesce(same_tag, tag)));
