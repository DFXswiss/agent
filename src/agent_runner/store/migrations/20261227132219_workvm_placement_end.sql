-- 20261227132219_workvm_placement_end: the ends of placements without a VM row, told to the hub until it takes them (ML-18)
-- requires: 20261226224858_workvm_placed
--
-- A placed work VM whose end the hub did not take keeps its row in `runner.workvm` (`deleting`), and the daemon tells
-- the hub again. A start that is given up before its placement got such a row has nothing to repeat from: this table
-- keeps that end - the placement and the reason, no key and no content - until the hub took it, also over a restart
-- (`agent_runner.workvm.placed_source`). The row goes then. Additive.
CREATE TABLE runner.workvm_placement_end (
    placement uuid PRIMARY KEY,
    reason text NOT NULL,
    given_up_at timestamptz NOT NULL
);
