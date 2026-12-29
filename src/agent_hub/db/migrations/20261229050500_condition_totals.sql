-- 20261229050500_condition_totals: how many conditions an act and a release offer hold, kept in their rows by triggers
-- requires: 20261228123000_person_acts
-- requires: 20261228164000_person_offers
--
-- The page of a pull request shows the first ten conditions an act of a person passed over and the first ten a release
-- would pass over, and says how many there are (contracts/changes/LISTS-CONDITIONS.md). KONZEPT E-101 wants the figures
-- of a page kept, not counted on asking. The triggers count them when the list is written and ignore what a writer
-- sends for the column, so the number and the list never differ:
--
-- - `person_act.passed_over_total`: the entries of `passed_over`.
-- - `release_own.conditions_total`: the entries of `conditions` in `offer`.
--
-- A generated column cannot hold them: a restore inserts every column of a backup by its name
-- (`agent_hub.backup.restore.insert`), which a generated column refuses.
--
-- The existing rows get the number by an update the triggers compute. `person_act` keeps one history row for each, as
-- for every update of it (`20261228123000_person_acts`); an act holds at most 80 conditions and the table one row per
-- act of a person, so the update is short. Additive: the previous hub code starts on this schema, never names the
-- columns, and its writes keep them current through the triggers.

ALTER TABLE hub.person_act ADD COLUMN passed_over_total integer;

CREATE FUNCTION hub.person_act_passed_over_total() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.passed_over_total := cardinality(NEW.passed_over);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.person_act_passed_over_total() FROM PUBLIC;

CREATE TRIGGER person_act_passed_over_total BEFORE INSERT OR UPDATE OF passed_over, passed_over_total ON hub.person_act
  FOR EACH ROW EXECUTE FUNCTION hub.person_act_passed_over_total();

UPDATE hub.person_act SET passed_over_total = NULL;
ALTER TABLE hub.person_act ALTER COLUMN passed_over_total SET NOT NULL;

ALTER TABLE hub.release_own ADD COLUMN conditions_total integer;

CREATE FUNCTION hub.release_own_conditions_total() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.conditions_total := jsonb_array_length(NEW.offer -> 'conditions');
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.release_own_conditions_total() FROM PUBLIC;

CREATE TRIGGER release_own_conditions_total BEFORE INSERT OR UPDATE OF offer, conditions_total ON hub.release_own
  FOR EACH ROW EXECUTE FUNCTION hub.release_own_conditions_total();

UPDATE hub.release_own SET conditions_total = NULL;
ALTER TABLE hub.release_own ALTER COLUMN conditions_total SET NOT NULL;
