-- 20261214104832_drop_unneeded_archives: retired on 2026-12-14, a no-op (owner's decision B; ADR-111 addendum 2026-12-14)
-- requires: 20261210092541_removed_archives
--
-- Merged with #1133, this migration dropped six archives of `20261210092541_removed_archives` (the chunks of checkpoints,
-- logs and attachments, the outbox receipts, the raw samples, the rollups and the request nonces) with their AFTER
-- DELETE triggers and trigger functions. The owner retired that full drop on 2026-12-14 (decision B, a narrower cleanup
-- instead), verbatim: „der hub speichert alles was der hub bekommt, nicht was local passiert“, „diese Dinge löschen“.
-- The narrower cleanup follows in its own pull request.
--
-- The file keeps its name and does nothing, so that no production release drops an archive: production never ran the
-- drop. DEV and STG ran its former text; `agent_hub.db.migrate.RETIRED` accepts the checksum of that text for this
-- version, so they migrate on, and `20261214151831_restore_archives` creates the six archives again there (on
-- production, where they exist with their rows, it changes nothing).

SELECT 1;
