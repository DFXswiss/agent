-- 20270102014000_support_people_due: The organizations still to be told that a person joined or left support, so an append to the platform log tells none (ADR-096, ADR-1191)
-- requires: 0038_support
--
-- When a person joins or leaves support, every organization with an active release is told: its audit, its admins, and
-- the rotations its releases owe then. An append to the platform log did that for each of them while it held the lock of
-- the log, so its time grew with their number. It now stores one row here, in the transaction that changes the roster;
-- the job `support.tell_people` (`agent_hub.support.jobs`), woken by the commit, tells one organization per transaction
-- and takes it off the row in the same one, so each is told once, also after a crash.
--
-- - `joined_ids`, `left_ids`: the users that joined and left with that append, together at least one.
-- - `org_ids`: the organizations not told yet, never none; the last one goes with the row.
-- - `at`: the time of the append (the time of the audit rows and of the notifications).
--
-- Additive only: a new table, empty. The previous hub code neither reads nor writes it and tells in the append itself.
-- The table holds only what waits, so the job reads it without an index.

CREATE TABLE hub.support_people_due (
  id         uuid        PRIMARY KEY,
  joined_ids uuid[]      NOT NULL,
  left_ids   uuid[]      NOT NULL,
  org_ids    uuid[]      NOT NULL CHECK (cardinality(org_ids) >= 1),
  at         timestamptz NOT NULL,
  CHECK (cardinality(joined_ids) + cardinality(left_ids) >= 1)
);

REVOKE ALL ON hub.support_people_due FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.support_people_due TO {writer};
