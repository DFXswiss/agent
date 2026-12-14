-- 20261212090638_pr_link_open: the partial index of the open pull-request links a list reads newest first
--
-- The list of a workgroup's links with `state=open` (`agent_hub.contexts.store.list_links` with `open_only`) lists only the
-- links the hub keeps as open: no `outcome` and no kept watch state `merged` or `closed` (ADR-608). A workgroup keeps
-- every link it ever had (KONZEPT E-66), so most of its rows have an outcome; this index holds only the rows without
-- one, in the order of the list (`pr_link_list` of `0028_pr_index`), so a page of the open list reads its rows
-- directly instead of skipping every ended link before it. The watch state is checked per row by its primary key.

CREATE INDEX pr_link_open ON hub.pr_link (wg_id, created_at DESC, epoch DESC, tag COLLATE "C" DESC)
  WHERE outcome IS NULL;
