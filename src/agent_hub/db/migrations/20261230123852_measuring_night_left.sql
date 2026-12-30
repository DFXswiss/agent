-- 20261230123852_measuring_night_left: since when the repository of an open night is not measured any more (ADR-2852)
-- requires: 20261230102058_measuring_nights
--
-- Whether a repository was measured during a night is known only while the night has not passed. The pass of the job
-- `measuring.night` that finds the repository of a coming night not measured keeps the time in `left_at`, and a pass
-- that finds it measured again before the window ended empties it. So a night the repository was not measured in is
-- never named as one without a run, whenever the repository comes back.
--
-- Additive: the previous hub code neither reads nor writes the column. No index: the job reads it with the open rows
-- (`measuring_night_open`).

ALTER TABLE hub.measuring_night ADD COLUMN left_at timestamptz;
