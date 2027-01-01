-- 20270101043000_core_branch_green_kinds: Which kinds of cause a green verdict proved a head of a listed branch free of (ADR-4679)
-- requires: 20261231070500_core_branch_red
--
-- A head may turn green while the hub could not read one of its lists: that verdict leaves the kind `rows` open
-- (`unsure`). Once the list was read and a row of it failed there, `green_at` alone counted as the proof that no row had
-- failed, and the cause named no commit. `green_kinds` keeps the kinds every green verdict of the head did not leave open.
--
-- It is null where no green verdict wrote it: on a head that was never green and on the rows the release before wrote or
-- writes, which does not know the column. `agent_hub.pulls.redbranch.origin` reads those by their last verdict, and the
-- judge fills the column for the head of each listed branch that is green at its first sweep, so no row is changed here.

ALTER TABLE hub.core_branch_head
  ADD COLUMN green_kinds text[] CHECK (green_kinds <@ ARRAY['code', 'rows', 'infrastructure', 'unclear']);
