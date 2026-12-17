-- 20261217120940_placement_turn: the round of every placement decision, the tie key of equal devices (ADR-1452)
--
-- Among devices of equal occupancy and equal load score the hub takes them in turn (`agent_hub.scheduler.occupancy.turn`).
-- The turn is moved by the decision's round, the next value of this sequence (`occupancy.next_turn`), read once per
-- decision under the placement lock (`agent_hub.scheduler.load.refreshed`): it only grows, so equal devices take turns
-- also when the fleet comes back to an equal state after its work ended, never the smallest device ID for good.
-- A sequence holds no informative data (KONZEPT E-66) and is never reset. The previous hub code never reads it.

CREATE SEQUENCE hub.placement_turn MINVALUE 0 START WITH 0;
GRANT USAGE ON SEQUENCE hub.placement_turn TO {writer};
