# Data model

- Table: `test_run`
  - Migrations: `20261220080000_test_run`, `20261224091500_test_run_state`
- Table: `test_run_files`
  - Migrations: `20261224093006_test_run_files`, `20261224101000_test_run_files_expiry`
  - Notes: the size and the end of the files a run left behind
- Table: `subscription_step`
  - Migrations: `20261221120000_subscription_step`, `20261224093006_subscription_step_fill`
  - Notes: the fill sets the step of the rows from before the column
