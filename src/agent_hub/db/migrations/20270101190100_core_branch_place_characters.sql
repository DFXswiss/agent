-- 20270101190100_core_branch_place_characters: the name of a place counted in characters (HOT-33, follow-up of #4995)
-- requires: 20270101060000_core_branch_place
--
-- `hub.core_branch_place.name` counted bytes, while an operation, the route that asks for a branch
-- (`agent_hub.pulls.device_writer.BRANCH_MAX`) and `hub.core_head_write.branch` count characters. The deletion of a
-- branch with a longer name outside ASCII was not kept, so a write of it counted forever. The check counts characters
-- now; every row kept so far has at most 255 bytes and so at most 255 characters. Checked without a long lock first
-- (`NOT VALID`), then validated. The longest name has 1020 bytes, which the primary key's index holds.

ALTER TABLE hub.core_branch_place DROP CONSTRAINT core_branch_place_name_check;
ALTER TABLE hub.core_branch_place ADD CONSTRAINT core_branch_place_name_check
  CHECK (char_length(name) BETWEEN 1 AND 255) NOT VALID;
ALTER TABLE hub.core_branch_place VALIDATE CONSTRAINT core_branch_place_name_check;
