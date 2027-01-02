-- 20270102121141_auto_merge_withheld: when a head first held back a reason of auto-merge that may prove harmless (ADR-695 section 10 point 7)
-- requires: 20261231064218_auto_merge_draft_holds
--
-- A reason the hub holds back from the task because what makes it red may prove harmless is told in its own name ten
-- minutes after the first report that held one of the head back (`agent_hub.automerge.store.WITHHELD_S`). `withheld`
-- keeps that time together with its head: the head key, a space and the Unix time with its fraction. So the time of
-- another head counts for none, and nobody has to clear it. It is no part of `told_key`, whose form stays the one the previous hub reads.
-- Null for every row before; additive: the previous hub code starts on this schema, and its writes name their columns,
-- so it leaves this one as it is. No default and no check: the change rewrites and reads no row.

ALTER TABLE hub.auto_merge_state ADD COLUMN withheld text;
