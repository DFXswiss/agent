-- 20261231235900_alert_state_history: every ended firing period of an alert rule is kept
-- requires: 20261212095639_row_history_bumps
-- requires: 20261231114500_alert_state
--
-- `hub.alert_state` holds the newest state of each rule and series alone, so a rule that is in order again overwrote when
-- it fired and for how long (KONZEPT E-66). `hub.keep_row()` keeps that period in `hub.row_history` when it ends: the key
-- names the rule and the labels, `old_values.since` its begin, `old_values.evaluated_at` the last evaluation it fired in
-- and `changed_at` its end. The period that still lasts stands in `hub.alert_state` itself.
--
-- `evaluated_at` moves with every evaluation and is a bump column: an evaluation that finds the rule still firing keeps
-- nothing. A pending or missing state that ends keeps nothing either; it was no alert. Labels name a device by its ID
-- alone. Additive: no column, index or grant changes, and the previous hub code never writes the table.

CREATE TRIGGER alert_state_history AFTER UPDATE ON hub.alert_state
  FOR EACH ROW WHEN (OLD.state = 'firing')
  EXECUTE FUNCTION hub.keep_row('hub', '', 'rule,labels', '', 'state,since,evaluated_at', '', 'evaluated_at');
