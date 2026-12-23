-- 20261223203015_session_question_attempt: The starts of a main session the runner prepared and its guest has not acknowledged yet, each with the question rule it handed (#2335)
--
-- `runner.session_question_attempt`: one row per start of a main session the runner prepared (`agent_runner.rules.
-- questions.amend`, also a resumed session): the runner's own identity of that start (`attempt_id`), the reasons of
-- the hub's question rule it handed the guest (`reasons`, the list, or null when it handed none), and whether its
-- request named that identity (`by_attempt`, true for a guest with the change `WORK-THROUGH-HANDOVER`). The guest only
-- acknowledges which start it accepted, in the form the start expects: a start with `by_attempt` only by its identity
-- in the guest's `session.state sandbox_ready`; a start without it by the rule a guest with `WORK-THROUGH-ACCEPTED`
-- alone names, which counts only when such an outstanding attempt handed exactly that rule, or, while the newest
-- outstanding attempt is one without it, by a record that names neither (an older guest). The runner promotes the
-- reasons it stored with the acknowledged attempt to `runner.session_question_rule`. The acknowledged attempt and every
-- older one of the session then go. An acknowledgement no outstanding attempt matches in its form changes nothing and
-- is logged (`runner.rules question_ack_unmatched`). The row holds no content of the session; the task wipe removes it
-- with the session.
CREATE TABLE runner.session_question_attempt (
    attempt_id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    reasons jsonb,
    by_attempt boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (reasons IS NULL OR jsonb_typeof(reasons) = 'array')
);
CREATE INDEX session_question_attempt_session ON runner.session_question_attempt (session_id, created_at, attempt_id);
