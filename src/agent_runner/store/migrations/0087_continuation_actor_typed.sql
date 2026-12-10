-- Whether the interrupted turn a pause or a continuation prompt belongs to was typed into the session's pane (KONZEPT
-- E-71, ADR-636 point 5): recorded next to `actor_id` (`credentials.acting.TURN_TYPED`), so the continuation keeps the
-- attached writer for the audit like every continuation keeps its acting user, and is a typed turn again
-- (`credentials.acting.prompt_accepted`): its operations are stamped `actor_typed`, a commit never names that guess
-- and a child never gets it.
ALTER TABLE runner.credit_pause
    ADD COLUMN actor_typed boolean NOT NULL DEFAULT false;
ALTER TABLE runner.model_pause
    ADD COLUMN actor_typed boolean NOT NULL DEFAULT false;
ALTER TABLE runner.platform_prompt
    ADD COLUMN actor_typed boolean NOT NULL DEFAULT false;
