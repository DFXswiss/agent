-- 20261223111312_session_question_rule: What the newest start of a main session handed its guest of the hub's question rule (ADR-2194)
--
-- `runner.session_question_rule`: per main session of this device, the reasons of the hub's question rule its newest
-- start the guest accepted handed to the guest (`reasons`, the list of `question_rule`), or null when that start handed
-- none - the switch `work_through` off, an older hub, a guest without the change `WORK-THROUGH`, or a rule out of form,
-- which the runner logs (`runner.rules question_rule_unusable`). The pre-check of `human.question`, `human.approval` and
-- `person.request` (`agent_runner.rules.questions.check`) refuses a question whose `reason` is none of these reasons,
-- and checks nothing for a session with null or without a row: its guest holds no rule and passes `AskUserQuestion` on
-- as before. It survives a restart of the daemon, so the pre-check and the guest never disagree about a start.
-- A start the runner prepares writes `pending` (`amend`, also a resumed session): `{reasons}` with the list or null,
-- what the request hands; only when the guest accepted that start (its `session.state sandbox_ready`, the runner's
-- observer `rules.questions`) does `pending` become `reasons`. A start the guest refused or never took leaves `reasons`
-- as the guest still holds them. The row holds no content of the session.
CREATE TABLE runner.session_question_rule (
    session_id uuid PRIMARY KEY,
    reasons jsonb,
    pending jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (reasons IS NULL OR jsonb_typeof(reasons) = 'array'),
    CHECK (pending IS NULL OR jsonb_typeof(pending) = 'object')
);
