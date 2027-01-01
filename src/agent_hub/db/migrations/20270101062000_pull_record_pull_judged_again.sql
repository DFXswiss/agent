-- 20270101062000_pull_record_pull_judged_again: the holds from before `by_person` are judged again, and a hold for the
-- role of a person ends with the role
-- requires: 20270101014500_pull_record_pull_by_person
--
-- - Until 20270101014500_pull_record_pull_by_person `merge_by` and `refused_by` also said that a link was set `off` or
--   that no admin's task created the pull request, so such a hold stayed with a person after both were gone. A build that
--   migration brought back names nobody. Nothing stored tells the parts apart, so each `person` is taken back here and the
--   hub judges the hold again with the facts it has (`agent_hub.records.outside_merge.judge_again`), without a build and
--   without a read of GitHub. Until then the page shows a person, as before; one that stays with a person for another
--   reason is judged the same again. A closed pull request counts too: reopened with the same head it shows its hold again,
--   and the hub judges it then.
-- - Index `pull_record_pull_unjudged`: the shown holds that wait for it.
-- - Index `pull_record_pull_not_admin`: the open rows held for the role of their person alone, which end once the person
--   is an admin or a merge owner (`agent_hub.records.outside_follow.ADMIT`).
--
-- Additive: no new column. The previous hub code shows a hold that waits for its judgement as a person's.

UPDATE hub.pull_record_pull SET merge_by = NULL
  WHERE merge_by = 'person' AND starts_with(merge_failure, 'held:');
UPDATE hub.pull_record_pull SET refused_by = NULL
  WHERE refused_by = 'person';

CREATE INDEX pull_record_pull_unjudged ON hub.pull_record_pull (org_id, id)
  WHERE hold IS NOT NULL
    AND (CASE WHEN hold IN ('held:ready_refused', 'held:light_refused') THEN refused_by ELSE merge_by END) IS NULL;
CREATE INDEX pull_record_pull_not_admin ON hub.pull_record_pull (org_id, id)
  WHERE state = 'open' AND merge_failure = 'held:not_admin';
