-- 20261222135500_pr_link_same: the oldest link of the same pull request, so a workgroup's open list counts each pull request once.
--
-- A link is the opaque tag of a pull request under one key epoch of the workgroup (`crypto.pr_link_tag`); after a
-- rotation of the workgroup key the same pull request has another tag, and a session that registers it again stores a
-- second link (`agent_hub.contexts.store.new_link`). The hub cannot see that two tags name one pull request: a device or
-- client that holds the keys names the tags of the pull request under the other epochs it holds (`aliases`, ADR-930
-- and ADR-1035 compute them the same way), and the hub marks every other link of that pull request with the oldest one
-- (`agent_hub.contexts.same.record`). The open list of a workgroup and its figures count each pull request once, by the
-- rule of `agent_hub.contexts.same` (`counted_link`); every link, its facts and its task stay as they are (KONZEPT E-66).
--
-- Additive: two nullable columns, both set or both null, and a partial index that finds the links marked with one
-- link. The previous hub code runs on this schema unchanged.

ALTER TABLE hub.pr_link
  ADD COLUMN same_epoch integer NULL,
  ADD COLUMN same_tag text NULL,
  ADD CONSTRAINT pr_link_same_pair CHECK ((same_epoch IS NULL) = (same_tag IS NULL));

CREATE INDEX pr_link_same ON hub.pr_link (wg_id, same_epoch, same_tag) WHERE same_tag IS NOT NULL;
