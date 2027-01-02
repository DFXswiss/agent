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
-- `failed_at` is the time of a computation of the pair that failed after the row was stored, null while none did. A
-- row with one is answered by its age alone, for five minutes after its own computation, and the job that stores the
-- next row of the pair clears it.
--
-- The columns are nullable without a default: no stored row is rewritten, so the statement takes no time that grows
-- with the rows. A row from before this migration has no `joined_seq`: it is answered to nobody until the job has
-- computed it again, which it does first, as for a pair without a row. The previous hub code starts on this schema
-- and neither reads nor writes the columns; a row it stores is computed again by the new code before it is answered.

ALTER TABLE hub.org_model_list
  ADD COLUMN joined_seq integer     NULL,
  ADD COLUMN failed_at  timestamptz NULL;
