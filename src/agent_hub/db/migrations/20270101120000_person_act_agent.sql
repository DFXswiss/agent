-- 20270101120000_person_act_agent: which agent of the person signed an act on GitHub (ADR-4749)
-- requires: 20261228123000_person_acts
-- requires: 20261229050500_condition_totals
--
-- `person_act.agent_id` is the person's agent with full access that signed the act's request itself, null for an act the
-- person signed. The envelope alone does not say it: an agent that holds the person's identity signs with the person's
-- key. The hub judges that agent's access again before the act is written and names it in every audit row
-- (`agent_hub.personacts.store`). No foreign key, as in `hub.audit`: the act outlives the agent's row.
--
-- The change is additive: the previous hub code neither reads nor writes the column, and stores only acts the person
-- signed. The row history of the table watches every column (`agent_hub.storage.history`), so its trigger stays.

ALTER TABLE hub.person_act ADD COLUMN agent_id uuid;
