-- 20261226231500_github_mirror_lost_facts: what the mirror knows it may have missed (ADR-2032 S9b, S9c, S9e, #3069)
-- requires: 20261226201500_github_mirror_review_number
-- requires: 20261222182000_github_delivery_ledger
--
-- `gh_review.edited`: whether a delivery `edited` of the review arrived. GitHub keeps the submission time of an edited
-- review, so nothing orders its texts, and `seq` may name the delivery of an older one: the reviews of a pull request
-- with an edited review are read at GitHub. The rows written before this migration count as edited, since nobody
-- noted it; a rebuild of the mirror writes them again. Added with a default, so no row is rewritten.
--
-- `gh_delivery_gap_lost`: the deliveries GitHub lists and the hub never stored, by event and time. A read of a session's
-- operation asks whether one of them may have changed its answer (`agent_hub.ghmirror.sessionread.LOST`).

ALTER TABLE hub.gh_review ADD COLUMN edited boolean NOT NULL DEFAULT true;
ALTER TABLE hub.gh_review ALTER COLUMN edited SET DEFAULT false;
CREATE INDEX gh_delivery_gap_lost ON hub.gh_delivery_gap (event, delivered_at)
  WHERE closed_by IS DISTINCT FROM 'stored' AND reason <> 'owner';
