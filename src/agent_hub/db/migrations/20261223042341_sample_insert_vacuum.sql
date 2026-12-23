-- 20261223042341_sample_insert_vacuum: autovacuum keeps the visibility map of hub.subscription_sample and hub.operator_sample current after a fixed number of inserted rows
-- requires: 0062_subscription_history
--
-- The job `subscriptions.prepare_courses` chooses the newest sample of each step from the indexes alone
-- (`agent_hub.subscriptions.history.PIECE_SAMPLES`, `PIECE_EVERY_SAMPLE`, `LABEL_SAMPLES`: index-only scans of
-- `subscription_sample_owner_bucket`, the primary keys and `operator_sample_read`); a key on a page the visibility map
-- does not mark all-visible is fetched from the table as well. Both tables receive mostly inserts, stored in the order
-- of time, and with the server default (`autovacuum_vacuum_insert_scale_factor` 0.2) an insert-triggered vacuum, which
-- sets the visibility map, starts only after a fifth of the table is new: about 468,000 samples at 1,000 records over 8
-- days, the newest 39 hours of every record. A piece over them read about 2,000 pages of the table for visibility, 105
-- to 148 ms cold (V11). A fixed threshold keeps the unvacuumed tail at about that many rows (plus what arrives during
-- the autovacuum naptime): 10,000 samples (50 minutes of 1,000 records measured every 5 minutes) and 1,000 token-file
-- samples (8 files of 4 devices over 2.6 hours), with which every piece statement stays within 100 ms cold (V11). Such a
-- vacuum reads only the pages changed since the last one (the visibility map skips the rest). As
-- `20261214231626_insert_vacuum_routing_tables`: storage parameters only, no rewrite, a SHARE UPDATE EXCLUSIVE lock for
-- the moment of the change, which blocks no read and no write of the table.

ALTER TABLE hub.subscription_sample SET (
    autovacuum_vacuum_insert_scale_factor = 0,
    autovacuum_vacuum_insert_threshold = 10000
);

ALTER TABLE hub.operator_sample SET (
    autovacuum_vacuum_insert_scale_factor = 0,
    autovacuum_vacuum_insert_threshold = 1000
);
