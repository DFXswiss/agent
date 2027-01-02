-- 20270102144453_covered_delivery_seq: which stored delivery the ID of a repository no installation reaches was read from (ADR-4518)
-- requires: 20261231233000_covered_name_taken
--
-- `covered_repo.delivery_seq`: the `seq` of the stored delivery (`hub.github_delivery_raw`) from whose body a batch of
-- the job `pulls.covered_repos` last read GitHub's ID of the repository (`agent_hub.pulls.covered.repos.SEEN_NEW`,
-- `agent_hub.pulls.covered.repos.SEEN`); null while no batch wrote one. The job adds the row of a new name with the ID
-- of its delivery before it reads the batch again, and a delivery of another repository under the same name can come
-- between the two, or any time later. A batch passes over the body of a name only where the row says the `seq` of
-- that very delivery; every other one is read, so the row gets the ID of the repository that has the name now. The
-- job kept this in the memory of its process before, which a restart and another hub do not have.
--
-- No foreign key: the column names a delivery of this hub's own store, which no export carries, and a row of
-- `hub.github_delivery_raw` is never referenced by a table of an organization.
--
-- Additive: the column is nullable, null means what held before (the body is read), and the previous hub code neither
-- reads nor writes it and runs on this schema unchanged. No row is deleted and no value is overwritten by the
-- migration (E-66). A change of the column is kept in `hub.row_history` like every change of the row but the bump
-- columns (trigger `covered_repo_history`); it changes only together with the ID or the state.

ALTER TABLE hub.covered_repo
  ADD COLUMN delivery_seq bigint CHECK (delivery_seq > 0);
