-- 20261230232000_measuring_pull_text: the text a refresh of a measuring run's pull request left open (ADR-2852)
-- requires: 20261230155500_measuring_refresh
--
-- `open_text` is what the open pull request has to say of the commit `text_sha`, kept with this commit before the branch
-- moves to it and emptied once GitHub took it. A pass that broke off in between is finished with exactly this text: the
-- rows of develop's lists it was made from may have changed by then, and no read of GitHub makes it again (E-93).
--
-- Additive: both columns are empty for the rows there are. The previous hub code neither reads nor writes them, so its
-- next commit leaves an older `text_sha` behind; the text counts only while `text_sha` is the commit of the run.

ALTER TABLE hub.measuring_run
  ADD COLUMN text_sha  text CHECK (text_sha ~ '^[0-9a-f]{{40}}$'),
  ADD COLUMN open_text text CHECK (length(open_text) <= 65536),
  ADD CONSTRAINT measuring_run_text CHECK (num_nonnulls(text_sha, open_text) <> 1);
