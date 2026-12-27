-- 20261227003000_org_member_span_fill_seed: a hub without an organization has no membership span to fill
-- requires: 20261215074814_org_member_span
--
-- The job `orgs.fill_member_spans` (`agent_hub.orgs.jobs`) writes the memberships that ended before
-- `20261215074814_org_member_span`. A hub without an organization has none: every later membership is written by the
-- projection of its append. The job still entered its cursor there and marked it done, in two transactions whose
-- commits wait for the disk and took over 100 ms while it was busy (ADR-1191, F-PR2306). This file writes the finished
-- cursor instead, so the job reads one row on such a hub and writes nothing.
--
-- A hub with organizations keeps its cursor, or none, and the job fills as before. A restore starts on an empty target,
-- so it holds this row; it checks the restored spans against the membership log (`projections`), so none is missing.
-- The hub is stopped while a migration runs, so no organization is created meanwhile.

INSERT INTO hub.org_member_span_fill (id, done)
SELECT 1, true WHERE NOT EXISTS (SELECT 1 FROM hub.org)
ON CONFLICT (id) DO NOTHING;
