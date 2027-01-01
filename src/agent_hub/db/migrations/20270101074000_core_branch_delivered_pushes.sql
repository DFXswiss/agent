-- 20270101074000_core_branch_delivered_pushes: how many pushes the hub took for a listed branch (follow-up of #4838)
-- requires: 20261226095417_core_branch_linear
--
-- A read of the branches remembers what the hub knew of each listed branch before it asked GitHub (`store.tips`) and
-- writes an answer with another head only while that is unchanged (`store.write_branch`). The kept head and the chain of
-- the pushes (`pushed_sha`, `linear_since`) do not show every delivery: after a missed push forced back to an ancestor,
-- the plain push forward to the kept head again changes neither of them. The hand-off (`agent_hub.pulls.handoff.LINEAR`)
-- counts every push it takes for the branch here, so the read sees it, whatever the push changed. A check of the branch
-- never counts.
--
-- Additive: 0 for every row; a hub from before this migration does not name the column and leaves it at its default.

ALTER TABLE hub.core_branch ADD COLUMN delivered_pushes bigint NOT NULL DEFAULT 0 CHECK (delivered_pushes >= 0);
