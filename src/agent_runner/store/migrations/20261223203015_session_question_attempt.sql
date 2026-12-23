-- 20261223203015_session_question_attempt: The starts of a main session the runner prepared and its guest has not acknowledged yet, each with the question rule it handed (#2335)
--
-- `runner.session_question_attempt`: one row per start of a main session the runner prepared (`agent_runner.rules.
-- questions.amend`, also a resumed session): the runner's own identity of that start (`attempt_id`), and the reasons
-- of the hub's question rule it handed the guest (`reasons`, the list, or null when it handed none). The guest only
-- acknowledges which start it accepted - a guest with the change `WORK-THROUGH-HANDOVER` names the attempt in its
-- `session.state sandbox_ready`, a guest with `WORK-THROUGH-ACCEPTED` alone names a rule, which counts only when an
-- outstanding attempt handed exactly that rule - and the runner promotes the reasons it stored with that attempt to
-- `runner.session_question_rule`. The acknowledged attempt and every older one of the session then go. An
-- acknowledgement no outstanding attempt matches changes nothing and is logged (`runner.rules question_ack_unmatched`).
-- The row holds no content of the session; the task wipe removes it with the session.
CREATE TABLE runner.session_question_attempt (
    attempt_id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    reasons jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (reasons IS NULL OR jsonb_typeof(reasons) = 'array')
);
CREATE INDEX session_question_attempt_session ON runner.session_question_attempt (session_id, created_at, attempt_id);
