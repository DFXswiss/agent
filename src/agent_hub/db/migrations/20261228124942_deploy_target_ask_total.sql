-- 20261228124942_deploy_target_ask_total: how many people a deploy target asks, kept in its row by a trigger
-- requires: 20261219165955_deploy_mailbox
--
-- A page of a workgroup's deploy targets holds the first people of each target and says how many it asks (`ask_total`,
-- contracts/changes/LISTS-REST.md). The hub counted them on every read; KONZEPT E-101 wants the figures of a page kept,
-- not counted on asking. The trigger `deploy_target_ask_total` counts them when `ask` is written and ignores what a
-- writer sends for the column, so the number and the people never differ.
--
-- A generated column cannot hold it: a restore inserts every column of a backup by its name
-- (`agent_hub.backup.restore.insert`), which a generated column refuses.
--
-- The existing rows get the number by an update of the column alone, which the trigger computes. The history trigger
-- watches `ask`, not the number (`20261219165955_deploy_mailbox`), so that update keeps no history row, and nothing
-- received is deleted or overwritten. A workgroup has few targets and each asks at most 20 people, so the update is
-- short. Additive: the previous hub code starts on this schema, never names the column, and its writes keep it current
-- through the trigger.

ALTER TABLE hub.deploy_target ADD COLUMN ask_total integer;

CREATE FUNCTION hub.deploy_target_ask_total() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.ask_total := cardinality(NEW.ask);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.deploy_target_ask_total() FROM PUBLIC;

CREATE TRIGGER deploy_target_ask_total BEFORE INSERT OR UPDATE OF ask, ask_total ON hub.deploy_target
  FOR EACH ROW EXECUTE FUNCTION hub.deploy_target_ask_total();

UPDATE hub.deploy_target SET ask_total = NULL;
ALTER TABLE hub.deploy_target ALTER COLUMN ask_total SET NOT NULL;
