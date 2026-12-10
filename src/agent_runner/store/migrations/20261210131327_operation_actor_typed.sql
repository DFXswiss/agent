-- Whether the turn an operation came from was text typed into the session's pane (KONZEPT E-72, ADR-636): stamped at
-- the receipt next to `actor_id` (`operations.journal`, from `runner.session.turn_typed`), because a held operation is
-- checked again later, when the session's own flag may describe another turn. The writer of a typed turn is the person
-- attached when the journal arrived, a guess for the audit, so `github.commit` never names that person as a
-- `Co-authored-by` on its own (`github.commit._turn_person`).
ALTER TABLE runner.operation
    ADD COLUMN actor_typed boolean NOT NULL DEFAULT false;
