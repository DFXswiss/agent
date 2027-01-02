-- 20270101061500_person_pull_working_base: the branch a repository without a release path works on (ADR-4749)
-- requires: 20261228191500_person_acts_any_repository
-- requires: 20261228231500_person_proof_record
--
-- `person_pull.working_base` is the base of the pull request when GitHub names it the default branch of its repository
-- and the repository has no branch `develop` or `staging` (`agent_hub.personacts.outside.working_base`). Only then a
-- base called `main` or `master` is no release base for an act of a person (`agent_hub.personacts.store.Pull`). Null
-- for every other base, for a read of before, and wherever GitHub did not answer: the name of the base decides there.
--
-- It holds the branch's name, not a yes or no: the previous hub code, beside this one during a rollout, writes a new
-- read without this column, and a name that is not the base of that read counts for nothing.
--
-- The change is additive: the previous hub code neither reads nor writes the column. The row history of the table
-- watches every column (`agent_hub.storage.history`), so its trigger stays as it is.

ALTER TABLE hub.person_pull ADD COLUMN working_base text CHECK (octet_length(working_base) BETWEEN 1 AND 255);
