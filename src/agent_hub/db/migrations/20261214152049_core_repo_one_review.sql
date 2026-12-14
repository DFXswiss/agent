-- 20261214152049_core_repo_one_review: the one-review waiver list of a core repository's .github/pr-guard.json (ADR-1137 sections 4 and 5)
-- requires: 20261214113029_pr_watch_text
--
-- `merge_ready` of a core pull request needs a Review 2, or only the Review 1 where `one_review_authors` of the
-- repository's `.github/pr-guard.json` on its default branch lists the author (the waiver of the A38 guard, ADR-1137
-- section 5). The reader reads that list and keeps it here, in the clear like every column of ADR-1137 section 8: the
-- GitHub logins it names. NULL while the reader has not read it yet: the webhook hand-off then never decides the
-- waiver; where the waiver alone would decide `merge_ready` it keeps only the stored `merge_ready`, and the class
-- comes from the derivation without the waiver (`waiting` becomes `merge_ready` when the kept flag is true; section
-- 4). An overwritten row stays kept by `hub.keep_row()` (trigger `core_repo_history` of 20261214110324_core_pulls).

ALTER TABLE hub.core_repo ADD COLUMN one_review_authors text[];
