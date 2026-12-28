-- 20261228231500_person_proof_record: the proof of a person's GitHub account belongs to one stored record
-- requires: 20261228191500_person_acts_any_repository
--
-- `github_account.proof_account` is the account GitHub named for the token of the person's own record, and `proof_sig`
-- the signature of exactly that record. The proof counts only while the person's primary `github` record in
-- `hub.credential` carries that signature and the account is still the named one, so removing, replacing or exchanging
-- the record ends it with the same commit, whichever route does it. `proven_account`, the proof without a record, is
-- read no more: every proof of before ends here, and the clients repeat it by themselves.
--
-- `person_pull.ruled` are those of `methods`, the merge methods the repository's settings allow, that a rule of the base
-- excludes; the person passes over such a rule, and GitHub judges it. Null while the methods are not known, and for a
-- read of before, whose `methods` hold only what the rules allow.
--
-- The hub deletes no row (rule E-66). Additive: the previous hub code neither reads nor writes the columns.

ALTER TABLE hub.github_account ADD COLUMN proof_account bigint CHECK (proof_account > 0);
ALTER TABLE hub.github_account ADD COLUMN proof_sig bytea CHECK (octet_length(proof_sig) = 64);
ALTER TABLE hub.github_account ADD CONSTRAINT github_account_proof
  CHECK ((proof_account IS NULL) = (proof_sig IS NULL));

ALTER TABLE hub.person_pull ADD COLUMN ruled text[]
  CHECK (ruled <@ ARRAY['merge', 'squash', 'rebase']);
