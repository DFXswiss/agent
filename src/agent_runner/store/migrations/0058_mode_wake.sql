-- The wake of a working mode's driver is a prompt of the platform like the branch keeper's notice (PROMPT-UNDELIVERED,
-- `modes.drivers.wake`):
-- - `runner.platform_prompt.cause` (HOT-28, migrations 0040, 0041 and 0048) also takes `mode`: the wake is stored with
--   the person who chose the mode before it is handed to the guest, so its turn is reported as the platform's
--   (`working` with the reason `platform_prompt`) and the hub never counts it as a delivered instruction of a person;
-- - `runner.mode_driver.wake_ref`: the operation whose wake is still to be handed over (NULL: none). A wake gives way
--   to an instruction of a person that waits for the session and is handed over at a later pass, never lost.
ALTER TABLE runner.platform_prompt DROP CONSTRAINT platform_prompt_cause_check;
ALTER TABLE runner.platform_prompt ADD CONSTRAINT platform_prompt_cause_check
    CHECK (cause IN ('credit', 'model', 'retry', 'branch', 'mode'));

ALTER TABLE runner.mode_driver ADD COLUMN wake_ref uuid;
