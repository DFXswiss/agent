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
-- memberships of a member that left and joined again before this migration are only in the log, whose entries are
-- signed texts that SQL does not fold: the job `orgs.fill_member_spans` (`agent_hub.orgs.jobs`) writes them at the
-- hub's start, before it serves a request, one org after the other with the projection's own code, each under that
-- org's row lock; `hub.org_member_span_fill` is its cursor (the last org done, `done` once every org is). An org whose
-- stored log does not verify is recorded in `pending` and skipped, and the hourly pass of the job retries it. After it
-- the table equals what `agent-hub rebuild-projections` writes; no person has to act and nothing is deleted from the log.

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

-- the cursor of the one-time fill: one row, written by the job's first pass (no row: the fill has not started; it is
-- hub-wide state, not exported, so a restore's empty target starts the fill again); `pending` the orgs whose stored
-- log did not verify when the fill reached them (they keep their newest membership until a later pass fills them)
CREATE TABLE hub.org_member_span_fill (
  id        smallint PRIMARY KEY CHECK (id = 1),
  after_org uuid     NULL,
  done      boolean  NOT NULL DEFAULT false,
  pending   uuid[]   NOT NULL DEFAULT ARRAY[]::uuid[]
);

REVOKE ALL ON hub.org_member_span_fill FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.org_member_span_fill TO {writer};
