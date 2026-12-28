-- 20261227204500_org_default_modes: The working modes a new task of the organization starts with (ADR-1417, ADR-1012)
-- requires: 20261212092241_task_handling
--
-- `hub.org_task_handling.default_modes` holds the working modes the clients preselect for a new task (ADR-1417
-- addendum "The default is a setting"): empty, or `coordinator`, the one mode that may be preselected (rule E-32). No
-- row, and every row stored before, means none. The previous hub code ignores the column and writes its default. The
-- trigger `org_task_handling_history` keeps the old value with the row (rule E-66).

ALTER TABLE hub.org_task_handling ADD COLUMN default_modes text[] NOT NULL DEFAULT ARRAY[]::text[]
  CHECK (default_modes <@ ARRAY['coordinator']::text[] AND cardinality(default_modes) <= 1);
