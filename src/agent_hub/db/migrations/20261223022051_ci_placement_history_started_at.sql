-- 20261223022051_ci_placement_history_started_at: Keep the claim time, placement time and size a CI placement loses in hub.row_history (rule E-66)
-- requires: 20261222190103_ci_placement
--
-- ML-20 (#2098): the target's claim of a placed CI check sets `started_at` (`agent_hub.ciplace.store.report`, state
-- `running`); a VM refused after the claim makes the row `requested` again and a cancel after the claim ends it, and both
-- set `started_at` to NULL. A placement anew after a refusal or a lost target (`agent_hub.ciplace.store.decide`)
-- overwrites `placed_at` and `memory_mib` with the new target's time and VM size. The history trigger of
-- `20261222190103_ci_placement` watched only `target_id`, `state` and `cancel` and keeps on an update only the old values
-- of the changed watched columns (`hub.keep_row`), so the claim's time and the first placement's time and size were lost
-- (E-66). The trigger now watches `started_at`, `placed_at` and `memory_mib` as well and keeps their old values, as
-- `20261222151509_work_start_history_reason` did for `work_start.memory_mib`. `refused` is not watched: the hub only
-- appends to it, so every earlier value is a prefix of the current one.
--
-- `started_at` changes only together with `state` (the claim sets both, a refusal or a cancel after it clears it with a
-- new state), and `placed_at` and `memory_mib` only with a placement, which changes `state` or `target_id`, so the
-- trigger fires on exactly the updates it fired on before (ADR-1191). The previous hub code runs on this schema
-- unchanged: the trigger only adds rows to `hub.row_history`.

DROP TRIGGER ci_placement_history ON hub.ci_placement;
CREATE TRIGGER ci_placement_history AFTER UPDATE ON hub.ci_placement
  FOR EACH ROW WHEN (OLD.target_id IS DISTINCT FROM NEW.target_id OR OLD.state IS DISTINCT FROM NEW.state
    OR OLD.cancel IS DISTINCT FROM NEW.cancel OR OLD.started_at IS DISTINCT FROM NEW.started_at
    OR OLD.placed_at IS DISTINCT FROM NEW.placed_at OR OLD.memory_mib IS DISTINCT FROM NEW.memory_mib)
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'id', '', 'target_id,state,cancel,started_at,placed_at,memory_mib', '');
