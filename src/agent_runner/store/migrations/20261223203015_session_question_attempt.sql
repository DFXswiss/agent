-- 20261223203015_session_question_attempt: The starts of a main session the runner prepared and its guest has not acknowledged yet, each with the question rule it handed (#2335)
--
-- `runner.session_question_attempt`: one row per start of a main session the runner prepared (`agent_runner.rules.
-- questions.amend`, also a resumed session): the runner's own identity of that start (`attempt_id`), the reasons of
-- the hub's question rule it handed the guest (`reasons`, the list, or null when it handed none), and the form of the
-- acknowledgement its guest gives (`ack_form`, from the guest's changes): `attempt` for a guest with the change
-- `WORK-THROUGH-HANDOVER`, which names the identity in its `session.state sandbox_ready`; `rule` for a guest with
-- `WORK-THROUGH-ACCEPTED` without it, which names the rule of the start it accepted; `none` for an older guest, which
-- names neither. An acknowledgement counts only for an outstanding attempt of its own form: by the identity; by the
-- rule, the newest such attempt that handed exactly that rule; by neither, only the newest outstanding attempt when
-- its form is `none`. The runner promotes the reasons it stored with the acknowledged attempt to
-- `runner.session_question_rule`. The acknowledged attempt and every older one of the session then go. An
-- acknowledgement no outstanding attempt matches in its form changes nothing and is logged (`runner.rules
-- question_ack_unmatched`). The row holds no content of the session; the task wipe removes it with the session.
CREATE TABLE runner.session_question_attempt (
    attempt_id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    reasons jsonb,
    ack_form text NOT NULL CHECK (ack_form IN ('attempt', 'rule', 'none')),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (reasons IS NULL OR jsonb_typeof(reasons) = 'array')
);
CREATE INDEX session_question_attempt_session ON runner.session_question_attempt (session_id, created_at, attempt_id);
