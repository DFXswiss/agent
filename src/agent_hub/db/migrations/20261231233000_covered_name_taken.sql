-- 20261231233000_covered_name_taken: since when the name of a covered repository is that of the repository it names now (ADR-4518, ADR-4675)
-- requires: 20261231160000_covered_told
--
-- `covered_repo.name_taken_at`: when the hub learned that another repository has the row's name, by GitHub's ID of the
-- repository (`agent_hub.pulls.covered.repos.KEEP`, `agent_hub.pulls.covered.store.LISTED`); null while the name
-- never changed its repository. GitHub gives the name of a renamed or deleted repository to another one, and the
-- platform's registrations, links and review records name a pull request by the repository's name and its number
-- (`hub.pull_record_pull`, `hub.pr_link_pull`, `hub.pr_involvement`). What they said before this time was said of the
-- repository before, so the pull request of the same number in the repository that has the name now takes none of it:
-- not that the platform created it, not its responsible task, not a review record
-- (`agent_hub.pulls.covered.store.SINCE`).
--
-- Additive: the column is nullable, null means what held before, and the previous hub code neither reads nor writes it
-- and runs on this schema unchanged. No row is deleted and no value is overwritten by the migration (E-66). A change
-- of the column is kept in `hub.row_history` like every change of the row but the bump columns (trigger
-- `covered_repo_history`).

ALTER TABLE hub.covered_repo
  ADD COLUMN name_taken_at timestamptz;
