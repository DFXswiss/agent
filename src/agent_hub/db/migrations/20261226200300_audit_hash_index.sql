-- 20261226200300_audit_hash_index: the audit keeps no index of its hashes (ADR-3022)
-- requires: 0001_hub
--
-- `hub.audit.hash` was UNIQUE, so every audit row also wrote a random leaf of an index of 64-character texts. No read
-- of the hub looks a row up by its hash: the append reads the head by `seq`, the recorder a noted row by `seq` and
-- hash. The constraint protects nothing the chain does not: the hashed text of a row holds its `seq`, the primary key,
-- and the hash of the row before, so two rows with one hash would need a collision of SHA-256, and a row copied under
-- another `seq` fails the verification of the chain (`agent-hub audit verify`, the job `audit.verify`). NOT NULL, the
-- form of the hash and the append-only triggers stay.
--
-- Dropping the constraint drops its index: a change of the catalogue under a short exclusive lock, no row is read,
-- changed or removed.

ALTER TABLE hub.audit DROP CONSTRAINT audit_hash_key;
