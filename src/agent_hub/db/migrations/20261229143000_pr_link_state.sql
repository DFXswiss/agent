-- 20261229143000_pr_link_state: the stored state of each linked pull request and the figures of a workgroup's links
-- requires: 0093_pr_watch
-- requires: 20261222193000_pr_link_pull
-- requires: 20261226171500_merge_obligation_open
--
-- A workgroup's list of open pull requests held every link without a known end, also the ones whose pull request the
-- hub never read, and one whose pull request the hub holds as merged or closed; its figures were added up at the
-- request (contracts/changes/PULLS-LINK-STATES.md, KONZEPT E-101).
--
-- `hub.pr_link_state` holds one row per link with what the lists filter, order and count by: `open` (the hub holds the
-- pull request as open), `ended` or `unknown`, the reason, the responsible person, the age class (the hours of the
-- largest bound the pull request is open for longer than: 0, 24, 72 or 168) and the facts of the open ones.
-- `hub.pr_link_figure` holds the number of links per workgroup, person (the nil ID: everybody), age bound and figure,
-- `hub.pr_link_task_total` the number of links the list of a task holds: its own and those of closed tasks it watches
-- (`watcher_id`, ADR-608 "Adopted links").
--
-- A new link gets its row from the trigger of `hub.pr_link`: unknown, not tied and not counted, so it is in no list
-- until the job worked it out. The job `contexts.link_states` (`agent_hub.contexts.linkstates`) writes the three tables,
-- and so does a member's change of a link in its own transaction; the removal of a link takes its row along.
-- `shown` holds what a row of a list shows besides (the merge state the watch keeps, `untold`, the auto-merge and the
-- obligation) and `repo_id` with `number` the pull request of the reader the state was read from, by which the job finds
-- a closed one that was opened again.
--
-- This migration reads and writes no stored link, so it holds the locks of its foreign key and trigger on `hub.pr_link`
-- only for a moment. The rows of the stored links are made and worked out in short transactions by the job
-- `contexts.link_states_fill` before the hub serves its first request (`at_start`): this repairs the links of ended and
-- of unread pull requests. A row whose `person_id` is null, or a link without a row, is not worked out yet.
--
-- The three tables are derived (`agent_hub.storage.history` class 3c), no export carries them: a restore inserts the links,
-- the trigger their rows, and the job fills them. The figures have no foreign key to `hub.wg`: `agent-hub
-- rebuild-projections` deletes and writes the rows of `hub.wg` again in one transaction, and a cascade would take the
-- figures of every workgroup along and wait for the job that writes them. The job deletes the figures of a workgroup
-- that is gone. The previous hub code runs on this schema unchanged.

CREATE TABLE hub.pr_link_state (
  wg_id     uuid        NOT NULL,
  epoch     integer     NOT NULL,
  tag       text        NOT NULL,
  state     text        NOT NULL DEFAULT 'unknown' CHECK (state IN ('open', 'ended', 'unknown')),
  reason    text        NULL DEFAULT 'not_tied'
    CHECK (reason IN ('merged', 'closed', 'not_core', 'not_tied', 'not_read_yet', 'read_failed')),
  counted   boolean     NOT NULL DEFAULT false,  -- the link that stands for its pull request (PR-LINK-SAME)
  person_id uuid        NULL,                    -- null only before the job's first look
  opened_at timestamptz NOT NULL,
  age_hours smallint    NOT NULL DEFAULT 0 CHECK (age_hours IN (0, 24, 72, 168)),
  kept      text        NULL CHECK (kept IN ('conflict', 'checking', 'clean', 'unknown')),
  untold    boolean     NOT NULL DEFAULT false,
  auto      text        NULL CHECK (auto IN ('waiting', 'merging', 'stopped')),
  rank      smallint    NOT NULL DEFAULT 5,
  obligated boolean     NOT NULL DEFAULT false,
  stale     boolean     NOT NULL DEFAULT false,
  repo_id   uuid        NULL,
  number    integer     NULL,
  shown     jsonb       NULL,                    -- null only before the job's first look
  opened_known boolean  NOT NULL DEFAULT false,  -- opened_at is GitHub's opening, not the time of a link
  task_id   uuid        NULL,                    -- the link's task when the row was worked out: its total counts it
  watcher_id uuid       NULL,                    -- the open task a closed task's link is watched for
  PRIMARY KEY (wg_id, epoch, tag),
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE,
  CHECK (CASE state WHEN 'open' THEN reason IS NULL WHEN 'ended' THEN reason IN ('merged', 'closed')
    ELSE reason IS NOT NULL AND reason NOT IN ('merged', 'closed') END)
);

CREATE INDEX pr_link_state_listed ON hub.pr_link_state (wg_id, state, opened_at DESC, epoch DESC, tag COLLATE "C" DESC)
  WHERE counted AND state <> 'ended';
CREATE INDEX pr_link_state_live ON hub.pr_link_state (wg_id) WHERE state <> 'ended' OR obligated;
CREATE INDEX pr_link_state_obligated ON hub.pr_link_state (wg_id, opened_at DESC, epoch DESC, tag COLLATE "C" DESC)
  WHERE obligated;
CREATE INDEX pr_link_state_closed ON hub.pr_link_state (wg_id, epoch, tag) WHERE state = 'ended' AND reason = 'closed';
CREATE INDEX pr_link_state_watcher ON hub.pr_link_state (watcher_id) WHERE watcher_id IS NOT NULL;

CREATE TABLE hub.pr_link_figure (
  wg_id     uuid     NOT NULL,  -- no foreign key: see "The three tables are derived" above
  person_id uuid     NOT NULL,  -- the nil ID: the links of everybody
  age_hours smallint NOT NULL CHECK (age_hours IN (0, 24, 72, 168)),
  figure    text     NOT NULL,
  links     integer  NOT NULL CHECK (links >= 0),
  PRIMARY KEY (wg_id, person_id, age_hours, figure)
);
CREATE INDEX pr_link_figure_people ON hub.pr_link_figure (wg_id, age_hours, links DESC, person_id)
  WHERE figure = 'open' AND links > 0 AND person_id <> '00000000-0000-0000-0000-000000000000';

CREATE TABLE hub.pr_link_task_total (
  task_id uuid    PRIMARY KEY REFERENCES hub.task (id) ON DELETE CASCADE,
  links   integer NOT NULL CHECK (links >= 0)
);

CREATE FUNCTION hub.pr_link_state_new() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.pr_link_state (wg_id, epoch, tag, opened_at) VALUES (NEW.wg_id, NEW.epoch, NEW.tag, NEW.created_at);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.pr_link_state_new() FROM PUBLIC;
CREATE TRIGGER pr_link_state_new AFTER INSERT ON hub.pr_link
  FOR EACH ROW EXECUTE FUNCTION hub.pr_link_state_new();
ALTER TABLE hub.pr_link ENABLE ALWAYS TRIGGER pr_link_state_new;

REVOKE ALL ON hub.pr_link_state, hub.pr_link_figure, hub.pr_link_task_total FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_state TO {writer};
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.pr_link_figure TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_task_total TO {writer};
