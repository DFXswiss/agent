-- 20270101150500_core_branch_place_unknown: a place of a branch the deliveries do not prove (follow-up of #4995)
-- requires: 20270101060000_core_branch_place
--
-- GitHub names the time of a push in whole seconds, and deliveries come in any order. A branch that was deleted and made
-- again within one second, and whose deletion is delivered last, was kept as deleted. Of a push and a deletion of the
-- same second, or of one without a time, nothing says which was later: the hand-off (`agent_hub.pulls.handoff.PLACE`)
-- keeps `present` null for it, the place is not known, until a push of a later second says it again.
--
-- Additive: every row stays as it is. The hub of before reads null as no place kept.

ALTER TABLE hub.core_branch_place ALTER COLUMN present DROP NOT NULL;
