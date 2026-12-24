-- 20261224090005_github_mirror_reason_head_seq: the index of the reasons that name a commit also holds seq (ADR-2032 S4, follow-up of the second review of #2256)
-- requires: 20261223164829_github_mirror_checks
--
-- The partial index `gh_sync_reason_head` (`20261223164829_github_mirror_checks`) holds the reasons that keep a commit
-- `unknown`: the open ones and the closed records of kind `delivery`, which stay in it for good. The replay of a
-- rebuild asks whether a record of one delivery names a commit already (`agent_hub.ghmirror.projector.RECORDED`:
-- repository, commit and `seq`). With the index keyed by repository and commit alone that lookup read every entry of
-- the commit - a commit may gather any number of such records - to find one `seq` or none.
--
-- The index is replaced by one with `seq` after the commit's columns and the same predicate: `RECORDED` reads the one
-- entry of its delivery, and the read of a commit's reasons (`agent_hub.ghmirror.ci.UNHELD`) still reads the commit's
-- entries by the first two columns. No row changes. `hub.gh_sync_reason` holds rows only where the switch
-- `github_mirror` is or was on.

DROP INDEX hub.gh_sync_reason_head;
CREATE INDEX gh_sync_reason_head ON hub.gh_sync_reason (repository_id, head_sha, seq)
  WHERE head_sha IS NOT NULL AND (closed_at IS NULL OR kind = 'delivery');
