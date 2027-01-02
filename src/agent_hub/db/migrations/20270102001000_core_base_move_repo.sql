-- 20270102001000_core_base_move_repo: A numbered move names a core repository the hub keeps (ADR-3826, fourth amendment)
-- requires: 20261231205000_core_base_move
-- requires: 20270101060100_release_tables_lock_order
--
-- The foreign key locks `core_repo` against writes. All pending migrations run in one transaction, which keeps every
-- lock to its end, so a key taken with the table would be held while the lock step still waits for the other tables:
-- a hub that holds one of these and writes `core_repo` would wait for the migrations and they for it, until the step
-- gives up after 60 seconds. Here the step holds `core_repo` already, as strongly as the key needs it. The table is new
-- in the same release, so the check of its rows reads next to nothing.

ALTER TABLE hub.core_base_move
  ADD CONSTRAINT core_base_move_repo_id_fkey FOREIGN KEY (repo_id) REFERENCES hub.core_repo (id);
