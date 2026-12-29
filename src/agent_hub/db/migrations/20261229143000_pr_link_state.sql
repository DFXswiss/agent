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
-- `hub.pr_link_figure` holds the number of links per workgroup, person (the nil ID: everybody), age bound and figure.
--
-- A new link gets its row from the trigger of `hub.pr_link`: unknown, not tied and not counted, so it is in no list
-- until the job worked it out. The job `contexts.link_states` (`agent_hub.contexts.linkstates`) writes both tables.
-- No writer of a link, its watch or its pull request touches them otherwise, so none waits for the job.
--
-- Back-fill: a row per stored link as the trigger gives it. The job's first pass runs before the hub serves its first
-- request (`at_start`) and works out every one of them: this repairs the links of ended and of unread pull requests.
--
-- Both tables are derived (`agent_hub.storage.history` class 3c), no export carries them: a restore inserts the links,
-- the trigger their rows, and the job fills them. The previous hub code runs on this schema unchanged.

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
  PRIMARY KEY (wg_id, epoch, tag),
  FOREIGN KEY (wg_id, epoch, tag) REFERENCES hub.pr_link (wg_id, epoch, tag) ON DELETE CASCADE,
  CHECK (CASE state WHEN 'open' THEN reason IS NULL WHEN 'ended' THEN reason IN ('merged', 'closed')
    ELSE reason IS NOT NULL AND reason NOT IN ('merged', 'closed') END)
);

INSERT INTO hub.pr_link_state (wg_id, epoch, tag, opened_at) SELECT wg_id, epoch, tag, created_at FROM hub.pr_link;

CREATE INDEX pr_link_state_listed ON hub.pr_link_state (wg_id, state, opened_at DESC, epoch DESC, tag COLLATE "C" DESC)
  WHERE counted AND state <> 'ended';
CREATE INDEX pr_link_state_live ON hub.pr_link_state (wg_id) WHERE state <> 'ended' OR obligated;
CREATE INDEX pr_link_state_obligated ON hub.pr_link_state (wg_id, opened_at DESC, epoch DESC, tag COLLATE "C" DESC)
  WHERE obligated;

CREATE TABLE hub.pr_link_figure (
  wg_id     uuid     NOT NULL REFERENCES hub.wg (id) ON DELETE CASCADE,
  person_id uuid     NOT NULL,  -- the nil ID: the links of everybody
  age_hours smallint NOT NULL CHECK (age_hours IN (0, 24, 72, 168)),
  figure    text     NOT NULL,
  links     integer  NOT NULL CHECK (links >= 0),
  PRIMARY KEY (wg_id, person_id, age_hours, figure)
);
CREATE INDEX pr_link_figure_people ON hub.pr_link_figure (wg_id, age_hours, links DESC, person_id)
  WHERE figure = 'open' AND links > 0 AND person_id <> '00000000-0000-0000-0000-000000000000';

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

REVOKE ALL ON hub.pr_link_state, hub.pr_link_figure FROM PUBLIC;
GRANT SELECT, UPDATE ON hub.pr_link_state TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.pr_link_figure TO {writer};
