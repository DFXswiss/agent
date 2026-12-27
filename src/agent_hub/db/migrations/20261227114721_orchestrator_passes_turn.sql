-- 20261227114721_orchestrator_passes_turn: the pass whose turn the hosted orchestrator is in
-- requires: 20261226180220_orchestrator_passes
--
-- While another orchestrator holds the claim on the passes, `agent_hub.orchestration.gate` refuses the writes of a pass
-- the hosted orchestrator still works on, and not those of a turn a person began. `turn_pass` says which of both it is:
-- the ID of the pass whose prompt began the turn, NULL once a person began one. It stays after the turn, since a pass a
-- pause cut goes on in a later one, and counts only while the session works. `agent_hub.orchestration.delivery` sets it
-- in the order the device reports the turns, as the transitions of one request carry one time. The other columns cannot
-- hold it: a cancelled pass is neither the open nor the last one, and its events are open again.
-- Additive: no stored row changes, and the previous hub code starts on this schema and ignores the column.

ALTER TABLE hub.orchestrator_passes ADD COLUMN turn_pass uuid;
