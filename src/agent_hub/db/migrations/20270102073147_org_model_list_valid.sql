-- 20270102073147_org_model_list_valid: a stored model list is answered only while it is valid for its pair and the current membership
-- requires: 20270101113202_org_model_list
--
-- A row of `hub.org_model_list` is the list of one organization for one person as a job computed it (ADR-5092). The
-- request answers it as it is, so the row says for which membership it was computed and whether it still stands
-- (ADR-5092, decision 16, `agent_hub.models.lists.ANSWERED`).
--
-- `joined_seq` is the membership the row was computed for: `hub.org_member.joined_seq` of the pair as the job read it
-- before it computed the row. A person who joins an organization again has a new one there, and the row of the earlier
-- membership is answered no more; the job computes the pair first, as one without a row.
--
-- `failed_at` is the time at which a computation of the pair began that failed, null while none did since the row's
-- own computation began. A row with one is answered by its age alone, for five minutes after its own computation, and
-- the row of a computation that began after the failure clears it. Success and failure are ordered by the time their
-- attempt began, not by their commits.
--
-- A failure of a pair without a row is kept as well, as a row that carries it alone: `listed` and `computed_at` may be
-- null from now on, which the jobs write both or neither. Such a row holds no list, is answered to nobody and counts as a pair without a
-- row wherever the jobs look for one; the first stored computation of the pair fills it.
--
-- The new columns are nullable without a default and the two existing ones only lose their NOT NULL: no stored row is
-- rewritten or read, so the statement takes no time that grows with the rows. A row from before this migration has no
-- `joined_seq`: it is answered to nobody until the job has computed it again, which it does first, as for a pair
-- without a row. The previous hub code starts on this schema and neither reads nor writes the new columns; a row it
-- stores is computed again by the new code before it is answered.

ALTER TABLE hub.org_model_list
  ADD COLUMN joined_seq integer     NULL,
  ADD COLUMN failed_at  timestamptz NULL,
  ALTER COLUMN listed      DROP NOT NULL,
  ALTER COLUMN computed_at DROP NOT NULL;
