-- 20261231074000_measuring_text_again: when the text of a measuring run's pull request goes out once more (ADR-2852)
-- requires: 20261230232000_measuring_pull_text
--
-- A pass that another one overtook can have a request with an older text under way when the newest text is written, and
-- GitHub keeps the one that arrives last. So the run keeps its text after GitHub took it, and `text_again_at` is the
-- time from which the hub sends it once more: by then no older request can still be under way. All of it is emptied
-- after that.
--
-- Additive: the column is empty for the rows there are. The previous hub code neither reads nor writes it, and a time it
-- leaves behind only lets the next text wait for it, for minutes.

ALTER TABLE hub.measuring_run ADD COLUMN text_again_at timestamptz NULL;
