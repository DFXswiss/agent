-- 20261215074814_org_member_span: every membership of a member of an organization, one row per join, for the device capacity chart
-- requires: 20261215032233_runner_usage
--
-- `hub.org_member` keeps one row per member of an org: a rejoin overwrites `joined_seq` and clears `removed_seq`
-- (`agent_hub.orgs.projection._members`), so the times of an earlier membership are lost there. The free capacity of
-- the device capacity chart counts a device in the steps of every membership it had (08-monitoring.md section 6.3,
-- Review 2 of #1265): this projection keeps one row per membership of a user or device - per join (`joined_seq`) the
-- entry that ended it (`removed_seq`, NULL while it runs). The times are the receipts of those entries
-- (`hub.membership_entry.received_at`). Written by the projection with `org_member` and rebuilt with it from the
-- append-only membership log (`agent-hub rebuild-projections`, `agent_hub.orgs.projections.rebuild_org`).
--
-- Back-fill: the newest membership of every member is its `org_member` row, copied here exactly. The earlier
-- memberships of a member that left and joined again before this migration are only in the log: the next
-- `agent-hub rebuild-projections` writes them (it folds the whole log, as for `0011_wg_access_inherited`); nothing is
-- deleted from the log.

CREATE TABLE hub.org_member_span (
  org_id       uuid    NOT NULL,
  principal_id uuid    NOT NULL,
  kind         text    NOT NULL CHECK (kind IN ('user', 'device')),
  joined_seq   integer NOT NULL CHECK (joined_seq >= 0),
  removed_seq  integer NULL,
  PRIMARY KEY (org_id, principal_id, joined_seq),
  CHECK (removed_seq IS NULL OR removed_seq > joined_seq)
);

REVOKE ALL ON hub.org_member_span FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.org_member_span TO {writer};

INSERT INTO hub.org_member_span (org_id, principal_id, kind, joined_seq, removed_seq)
SELECT org_id, principal_id, kind, joined_seq, removed_seq FROM hub.org_member;
