-- 20261227174500_ci_start_by_hub: a start of checks the hub orders itself has no actor (ADR-3419)
-- requires: 20261223180000_ci_start
--
-- `ci_start.actor_id` (uuid) may be null: the hub ordered the start itself (`agent_hub.cistart.jobs`), because the CI
-- controller owes a reviewed head its light checks. Every start a member asks for keeps its member. Only the constraint
-- goes, so no row is rewritten and the table is not scanned; the previous hub code writes and reads as before.

ALTER TABLE hub.ci_start ALTER COLUMN actor_id DROP NOT NULL;
