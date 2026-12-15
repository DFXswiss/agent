-- 20261214181503_review_claims: one live review comment of a kind per pull request, head and result (ADR-1145)
-- requires: 20261214072516_work_logs
--
-- `hub.review_claim`: the review comment an operation the hub accepted is to post (`agent_hub.operations.reviews.claim`,
-- check H3b of the registration): the workgroup, the pull request as the device names a link of one (`epoch`, `tag`:
-- `crypto.pr_link_tag` of repository and number under the workgroup key of that epoch, an opaque tag as in
-- `hub.dedupe_slot` and `hub.milestone_pr`; the hub reads neither), the head, the kind (`first` for Review 1, `second`
-- for Review 2) and the result: the number of defects and, for Review 2, its `blocks_merge` (null for Review 1 and for a
-- Review 2 whose block names none; a newer Review 2 with `blocks_merge` false clears an older blocking one, so it is no
-- repetition). The unique index `review_claim_live` holds at most one live row per workgroup, pull request, head, kind
-- and result - a null `blocks_merge` equal to another (`NULLS NOT DISTINCT`) -, so of two registrations close together
-- that both read no posted review the second is refused (`review_duplicate`). A row is released when its operation
-- fails or expires (`released_at`, set once, `agent_hub.operations.reviews.release`) and never deleted (KONZEPT E-66).
-- Every column holds an ID, a commit ID, a word, a number, a flag or a time; the previous hub code names none of it.

CREATE TABLE hub.review_claim (
  operation_id uuid PRIMARY KEY,
  wg_id uuid NOT NULL,
  epoch integer NOT NULL CHECK (epoch >= 1),
  tag text NOT NULL,
  head text NOT NULL CHECK (char_length(head) IN (40, 64) AND head ~ '^[0-9a-f]+$'),
  run text NOT NULL CHECK (run IN ('first', 'second')),
  defects integer NOT NULL CHECK (defects >= 0),
  blocks_merge boolean CHECK (run = 'second' OR blocks_merge IS NULL),
  created_at timestamptz NOT NULL,
  released_at timestamptz
);

CREATE UNIQUE INDEX review_claim_live ON hub.review_claim (wg_id, tag, head, run, defects, blocks_merge)
  NULLS NOT DISTINCT WHERE released_at IS NULL;

GRANT SELECT, INSERT, UPDATE ON hub.review_claim TO {writer};
