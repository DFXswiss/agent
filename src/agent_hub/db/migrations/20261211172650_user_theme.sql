-- 20261211172650_user_theme: the theme a person chose for the web client (ADR-906 section 10, work package WM-04)
--
-- `user_settings.theme` is a plaintext preference like `locale` (02-data-model.md section 2.1): a code of the closed
-- list `system`, `light`, `dark`. `system` is the value of a person who chose nothing: the web client then follows
-- the device (`prefers-color-scheme`). The person's choice is stored centrally (KONZEPT E-50) and written with
-- `PUT /v1/me/settings` (`theme`, optional: without it the stored value stays).
--
-- The column and its check are there in every environment, also where the feature `work_management` is off (ADR-906
-- section 12, invariant 10): the switch gates the field of the route, not the validity of the stored value. The
-- change is additive: the previous hub code inserts and updates `user_settings` without naming the column, so a new
-- row takes the default and an updated row keeps its theme (invariant 6). An overwritten theme stays in
-- `hub.row_history` through the table's existing trigger (rule E-66).

ALTER TABLE hub.user_settings ADD COLUMN theme text NOT NULL DEFAULT 'system'
  CONSTRAINT user_settings_theme_check CHECK (theme IN ('system', 'light', 'dark'));
