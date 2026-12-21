-- 20261221211158_pr_watch_pull: the hub keeps the core pull request of a watched link, so the watch reads its state from the hub's reader (ADR-1316 P3)
-- requires: 20261214164540_pr_watch_text_lines
-- requires: 20261214110324_core_pulls
--
-- ADR-1316 work package P3 (`agent_hub.contexts.watch`, "The state from the hub's reader"): the conflict watch takes a
-- linked pull request's state from the hub's reader of ADR-1137 (`hub.core_pull`) instead of the device's read at
-- GitHub. A link is a sealed tag (04-crypto.md section 4.11a), so the hub cannot name its pull request; the watching
-- device names it in the clear in its report (`pull {repo, number}`), only for a workgroup of the core organization
-- and a coordinated core repository, as its involvement rows do (ADR-1137 section 6). Two columns of
-- `hub.pr_link_watch`:
--
-- `pull_repo_id`: the core repository (`hub.core_repo`) of the link's pull request, null while no report named one of a
-- listed coordinated core repository of the link's organization. `pull_number`: its number. Both or none.
--
-- Neither column is watched by the row history of the table (20261210092540_row_history): the pair only joins the link
-- to the reader's row, which keeps its own history. The previous hub code writes the same rows without the two columns,
-- so it runs on this schema unchanged.

ALTER TABLE hub.pr_link_watch
  ADD COLUMN pull_repo_id uuid NULL REFERENCES hub.core_repo (id),
  ADD COLUMN pull_number integer NULL CHECK (pull_number > 0),
  ADD CONSTRAINT pr_link_watch_pull_both CHECK ((pull_repo_id IS NULL) = (pull_number IS NULL));
