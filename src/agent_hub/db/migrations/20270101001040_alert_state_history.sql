-- 20270101001040_alert_state_history: keep each period in which an alert rule fired (ADR-4754, rule E-66)
-- requires: 20261231114500_alert_state
-- requires: 20261210092540_row_history
--
-- `hub.alert_state` holds the newest state of each alert rule and series, and the next state overwrites it. When a rule
-- fired and for how long stands nowhere else, so `hub.keep_row()` keeps the old `state` and `since` of a row that fired
-- once its state changes: `since` is the begin of the period, the time of the history row its end. The period that runs
-- is the live row. The rows are selected by nobody (`none`), so no organization's export carries the IDs of devices in
-- their labels. Structure only: it enters no row. Additive: the previous hub code writes the table as before.

CREATE TRIGGER alert_state_history AFTER UPDATE ON hub.alert_state
  FOR EACH ROW WHEN (OLD.state = 'firing')
  EXECUTE FUNCTION hub.keep_row('none', '', 'rule,labels', '', 'state,since', '');
