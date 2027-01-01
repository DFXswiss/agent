-- 20270101172500_alert_period_end: a kept firing period of an alert never ends before it begins (ADR-4754, rule E-66)
-- requires: 20270101001040_alert_state_history
--
-- `hub.keep_row()` keeps the old `state` and `since` of a row of `hub.alert_state` that fired: `since` is the begin of the
-- period and `changed_at` of the history row, PostgreSQL's time, its end. A hub process of the release before began a
-- period by its own clock, which can be a little ahead, so a period that ended at once ended before it began. This
-- trigger takes the later of the two as the end, for every writer. It fires for the history rows of `hub.alert_state`
-- alone; those of every other table, and `hub.keep_row()` itself, stay as they are.
--
-- Structure only: it enters no row and changes none that is stored. The previous hub code writes the table as before.

CREATE FUNCTION hub.row_history_alert_end() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.changed_at := greatest(NEW.changed_at, (NEW.old_values ->> 'since')::timestamptz);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.row_history_alert_end() FROM PUBLIC;

CREATE TRIGGER row_history_alert_end BEFORE INSERT ON hub.row_history
  FOR EACH ROW WHEN (NEW.table_name = 'alert_state')
  EXECUTE FUNCTION hub.row_history_alert_end();
