-- 20270102043552_core_branch_place_move: Every delivered push is numbered by the database, whichever hub takes it (ADR-3826, fifth amendment)
-- requires: 20261231205000_core_base_move
-- requires: 20270101060000_core_branch_place
-- requires: 20270102001000_core_base_move_repo
--
-- The hand-off of a push gave its branch the next number of `hub.core_base_move`, which tells a read under way that the
-- base moved. A hub of the version before gives none, so while it runs beside the new one (a rolling start) an older
-- answer could pass for the current merge state; and a hand-off that failed took its number back, although the delivery
-- was kept.
--
-- Every hub since 20270101060000_core_branch_place keeps the place of the pushed branch for each row of the repository's
-- name, listed or not, before the rest of the hand-off and in a savepoint of its own. So the number is given there: this
-- trigger runs before each row that statement proposes, also for a push older than the kept one, which then changes no
-- place. It takes the lock of the repository's heads first (`agent_hub.pulls.locks`, the same key), so the numbers become
-- visible in their order; that statement takes the repositories in the order of their IDs and holds no row of a branch or
-- of a pull request yet. A name over 255 bytes has no row there and is the base of no kept pull request.
--
-- A restore inserts its rows with the triggers off and carries the numbers themselves. No row is written here. The lock
-- of `core_branch_place` is one the release's step 20270101060030_release_lock_name_order takes already.

CREATE FUNCTION hub.core_branch_place_move() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF octet_length(NEW.name) > 255 THEN
    RETURN NEW;
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('core_heads:' || NEW.repo_id, 0));
  INSERT INTO hub.core_base_move (repo_id, name, org_id, moved, moved_at)
    SELECT NEW.repo_id, NEW.name, NEW.org_id, COALESCE(max(k.moved), 0) + 1, NEW.at
      FROM hub.core_base_move k WHERE k.repo_id = NEW.repo_id
    ON CONFLICT (repo_id, name) DO UPDATE SET moved = EXCLUDED.moved, moved_at = EXCLUDED.moved_at;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_branch_place_move() FROM PUBLIC;

CREATE TRIGGER core_branch_place_move BEFORE INSERT ON hub.core_branch_place
  FOR EACH ROW EXECUTE FUNCTION hub.core_branch_place_move();
