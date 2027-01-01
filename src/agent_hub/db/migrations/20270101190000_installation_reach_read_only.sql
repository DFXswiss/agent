-- 20270101190000_installation_reach_read_only: the repositories an installation reaches and may only read (HOT-33, follow-up of #4995)
-- requires: 20261222193000_pr_link_pull
--
-- The hub names the platform's own App to write a repository its installation reaches
-- (`agent_hub.pulls.device_writer`). Reaching it is no right to write it: an installation whose account granted less
-- than the App asks for lists the same repositories, and GitHub then refuses the branch or its pull request.
-- `read_only` holds the names of `repos` whose installation lacks the right to write contents or pull requests, by the
-- hub's verification of that installation when GitHub answered (`agent_hub.dfx_app.provider.may_write`), written with
-- every kept answer.
--
-- Additive: an empty list until the next answer, and the hub of before neither reads nor writes the column.

ALTER TABLE hub.installation_reach ADD COLUMN read_only text[] NOT NULL DEFAULT '{{}}';
