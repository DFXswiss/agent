-- 20261224130000_core_pull_finished_draft: partial indexes of the open drafts that are finished by the reader's rows and of the open pull requests with a clean Review 1, for the hub's own merge of a finished pull request
-- transaction: none
-- requires: 20261222215219_core_pull_finished
--
-- While the switch `hub_self_merge` is on, the hub also decides the drafts whose reader's rows show Review 1 and
-- Review 2 of exactly the head without a defect and no failed check (`agent_hub.automerge.hubdecide._FINISHED_DRAFTS`).
-- The index `core_pull_finished` holds only pull requests that are no draft. This partial index holds the drafts of the
-- same condition, so the statement reads only them, however many drafts are open. Its predicate is the statement's
-- condition word for word, so the planner can prove it. Additive: the previous hub code ignores it.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.core_pull` and cannot run in a transaction block.
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time, and a
-- rerun after an interruption runs every statement again, so the drop at the start removes only an invalid or complete
-- `core_pull_finished_draft`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

-- `core_pull_review1_clean` serves the pull requests whose Review 2 follows the merge (`hubdecide._REVIEWED_ONCE`,
-- ADR-1153, amendment of 2026-12-24): Review 1 of exactly the head without a defect and no failed check, drafts or not.

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_finished_draft;
CREATE INDEX CONCURRENTLY core_pull_finished_draft ON hub.core_pull (repo_id, number)
  WHERE state = 'open' AND draft
    AND (review1_on_head AND review1_result = 'no_defect' AND review2_on_head AND review2_result = 'no_defect'
      AND ci <> 'failure');
DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_review1_clean;
CREATE INDEX CONCURRENTLY core_pull_review1_clean ON hub.core_pull (repo_id, number)
  WHERE state = 'open' AND review1_on_head AND review1_result = 'no_defect' AND ci <> 'failure';
