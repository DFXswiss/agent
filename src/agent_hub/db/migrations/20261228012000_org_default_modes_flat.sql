-- 20261228012000_org_default_modes_flat: The default working modes are a flat list, empty or `coordinator` (ADR-1417)
-- requires: 20261227204500_org_default_modes
--
-- The CHECK of 20261227204500_org_default_modes compared elements only, so it let a nested list such as
-- '{{coordinator}}' through, which neither the answer of the API nor the backup takes. This one names the two values
-- the column may have. The hub never wrote another one, so every stored row passes; the previous hub code writes only
-- these two.

ALTER TABLE hub.org_task_handling DROP CONSTRAINT org_task_handling_default_modes_check;
ALTER TABLE hub.org_task_handling ADD CONSTRAINT org_task_handling_default_modes_check
  CHECK (default_modes = ARRAY[]::text[] OR default_modes = ARRAY['coordinator']::text[]);
