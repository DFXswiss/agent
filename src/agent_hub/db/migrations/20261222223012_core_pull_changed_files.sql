-- 20261222223012_core_pull_changed_files: The reader keeps GitHub's count of the changed files of a pull request and the head it was read for (ADR-1417 addendum, no review of a head without change)
-- requires: 20261214110324_core_pulls
--
-- Live run of the coordinator mode on 2026-12-22 (task #2407, DFXswiss/agent#2041 at 09f9515 and #2144 at 0367779):
-- right after a task opened its draft pull request on the signed empty start commit, the coordinator ordered
-- `review_1` of a head that adds nothing to its base. The hub's facts build (`hub.core_pull_facts`) reads the files
-- of a pull request, but it may come long after a new head, so the machine would order the job before it knows.
--
-- `hub.core_pull.changed_files`: GitHub's `changedFiles` of the pull request (the files of the diff between the merge
-- base with the base branch and the head), read by the reader with the pull request itself (`pulls.graphql.PULL_QUERY`,
-- `pulls.store.write_pull`); `changed_files_head`: the head SHA of the same answer. Only an answer in which GitHub had
-- computed the merge state of the head writes them (`pulls.store.changed_files_of`): GitHub may answer the count of a
-- new head as 0 before it computed its diff. The webhook hand-off writes the
-- head without the count, so the count stands only for `changed_files_head`; the coordinator reads a head as one
-- without change only while `changed_files` is 0 and `changed_files_head` is the row's `head_sha`
-- (`agent_hub.coordinator.store._facts_of`, `machine.Facts.unchanged`). Null for every existing row until its next
-- read. A row without a count, or with the count of another head, reads as not counted yet
-- (`machine.Facts.change_read` false): a newly observed head waits at most `CARRY_WAIT` for the reader's count, and a
-- head observed earlier decides as before. Counts and a SHA, no personal data; the
-- history trigger copies the whole row (`hub.keep_row()`), so it needs no change. The previous hub code names its
-- columns in its INSERT and UPDATE, so it runs unchanged and leaves them null. Additive.

ALTER TABLE hub.core_pull
  ADD COLUMN changed_files integer CONSTRAINT core_pull_changed_files CHECK (changed_files >= 0),
  ADD COLUMN changed_files_head text
    CONSTRAINT core_pull_changed_files_head CHECK (changed_files_head ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  ADD CONSTRAINT core_pull_changed_files_read CHECK ((changed_files IS NULL) = (changed_files_head IS NULL));
