-- 20270102193000_sign_in_rounds: a long list of sign-ins is counted in one pass (05-runner.md section 11.3)
-- requires: 20270102090112_sign_in_places
--
-- A list of sign-ins longer than one report comes in several, in the order of the queue
-- (`agent_hub.requests.places`). `sign_in_place_order` finds the range of a report and the last one that waits before
-- it, `sign_in_place_running` those that run, whose number the memory of the device bounds. So no report reads the rows
-- of another one.
--
-- `refused` is why the device did not start a sign-in the hub had admitted: `memory_low`, too little memory left. It is
-- kept while the sign-in waits again, up to its next admission.
ALTER TABLE hub.sign_in_place ADD COLUMN refused text CHECK (refused IN ('memory_low'));

CREATE INDEX sign_in_place_order ON hub.sign_in_place (device_id, (kind <> 'request'), since, id);
CREATE INDEX sign_in_place_running ON hub.sign_in_place (device_id) WHERE place IS NULL;
