-- 20261214104512_auto_merge_classed: the hub's decision of a link only the classes of its repository make a candidate names whether it was decided on a head in a class (ADR-695, addendum of 2026-12-14)
-- requires: 20261212055535_auto_merge_restarted
--
-- `classed` is true while the row is the hub's decision on a head in a class (`markdown`, `tests`) of a link whose
-- setting is `inherit` while its task's mode is off, so only the classes of its repository make it a candidate. Such a
-- link shows its state and may carry out an attempt the assignment hands it only while the row is `classed`: a row the
-- hub decided while the setting or the mode wanted the link (a refusal, an attempt ordered then) is not shown and not
-- carried out for it once only its class could want it. A decision of a link its setting or mode wants, and a head in
-- no class, write false. Additive: the default is false, and the previous hub code starts on this schema and ignores
-- the column.

ALTER TABLE hub.auto_merge_state ADD COLUMN classed boolean NOT NULL DEFAULT false;
