-- 20261229201500_fleet_answer_moved: what an operator changed since the build of the stored fleet answer, with every number it moves, so no request counts it (KONZEPT E-101)
-- requires: 20261227182414_fleet_answer_form
--
-- A pause, a class or a retirement of a device shows in the next answer of `GET /v1/platform/fleet`, before the next
-- build (`agent_hub.platform.fleet_store`). Until now each request compared the devices with the build and counted the
-- totals and the figures anew. The hub now does this once, when the change is made, and stores the result here
-- (`fleet_store.lay`, `fleet_pages.moved`): JSON with the devices that left, the changed values of the others, the
-- figures and the totals. NULL while nothing changed since the build; every store of a build sets it anew.
--
-- Additive: a hub of the release before neither reads nor writes the column. An answer that hub stored has the form 4,
-- which a hub of this release does not read (`fleet_store.FORM`), so a `moved` it left behind is never shown.

ALTER TABLE hub.fleet_answer ADD COLUMN moved text NULL;
