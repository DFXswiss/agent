-- 20270102011000_core_repo_worked_listed: the digest of the open pull requests a pass listed (#5337)
-- requires: 20270101172000_core_repo_worked
--
-- `listed` is the SHA-256 of the IDs of the open pull requests of the repository that the pass of `worked_at` listed,
-- in their order and joined by commas, written with `worked_at` and moved with it. The settlement after a save
-- (`agent_hub.pulls.shown.PROVEN`) counts the repository from the note only when its open pull requests now are exactly
-- those, so a pull request the pass did not list - one opened or reopened since, also one whose read began before the
-- listing and was stored after it - keeps the repository to the next pass, and no clock of a reader or of another hub
-- takes part (Review 1 of #5337).
--
-- Additive: the hub of before neither reads nor writes it; a row it inserts has none, which proves nothing, and a row it
-- moves keeps the digest of an older pass, which proves only a repository whose open pull requests are still exactly
-- those of that pass, each stored of its present facts. Derived, no history: the next pass writes it.

ALTER TABLE hub.core_repo_worked ADD COLUMN listed bytea;
