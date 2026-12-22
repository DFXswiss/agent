-- 20261222215219_core_pull_finished: a partial index of the open pull requests that are no draft and finished by the reader's rows, for the hub's own decision of finished links (ADR-695 section 10 point 9)
-- requires: 20261214110324_core_pulls
--
-- The hub decides a finished link itself every few seconds (`agent_hub.automerge.hubdecide._FINISHED_PULLS`, the job
-- `automerge.hub_decide`). Its statement starts from the open pull requests that are no draft and whose reader's rows
-- show Review 1 and Review 2 of exactly the head without a defect and no failed check (`hubfacts.FINISHED`). Without an
-- index that fits that filter it read every row of `hub.core_pull` while few or none were finished - the usual state
-- (Review 2 of #2083 at aa7aca36). This partial index holds only those pull requests, so the statement reads only
-- them, however many pull requests are open. Its predicate is the statement's condition word for word, so the planner
-- can prove it. Additive: the previous hub code ignores it.

CREATE INDEX core_pull_finished ON hub.core_pull (repo_id, number)
  WHERE state = 'open' AND NOT draft
    AND (review1_on_head AND review1_result = 'no_defect' AND review2_on_head AND review2_result = 'no_defect'
      AND ci <> 'failure');
