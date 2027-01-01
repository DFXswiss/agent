-- 20270101183200_core_pull_count: how many open pull requests each core repository has, counted before a page asks
-- requires: 20261231145500_core_pull_merge_state
--
-- KONZEPT E-101: no request counts what a page shows. The summary of the core repositories, the page of a GitHub owner
-- and the total of a list counted the open pull requests in the request; now the job `pulls.counts`
-- (`agent_hub.pulls.counts`) counts them after each change and they read one row by its key.
--
-- One row per listed core repository and one per organization over all of them (`repo_id` null), each for everybody
-- (`user_id` null); and the same for a person who ignores a pull request there (ADR-1035 amendment 1), without the
-- ignored ones. Somebody without a row of their own is answered with the one of everybody. `repo_id` is the row of
-- `hub.core_repo`, named without a foreign key as in every record of numbers: the row holds no state of a pull request.
--   - `open` to `release`: what the summary shows; `ignored`: how many open ones were left out for the person;
--   - `listed` to `listed_superseded`: the open ones that are no release, in all and by the class a list shows;
--   - `state_open` to `state_progress`: what the page of a GitHub owner shows, for every member alike.
--
-- Back-fill: the rows of everybody, from the stored columns of `hub.core_pull`. The first pass of the job, seconds after
-- the start, writes the rows of the persons who ignore something and leaves out a review of a source that counts no more.
-- A new table and reads only: no lock that a request or a writer of another table waits for. The previous hub code runs
-- on this schema unchanged and does not read the table; what changes meanwhile, the first pass counts.
--
-- IDs, numbers and times only.

CREATE TABLE hub.core_pull_count (
  id                bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id            uuid        NOT NULL,
  repo_id           uuid,
  user_id           uuid,
  open              integer     NOT NULL CHECK (open >= 0),
  draft             integer     NOT NULL CHECK (draft >= 0),
  conflict          integer     NOT NULL CHECK (conflict >= 0),
  red               integer     NOT NULL CHECK (red >= 0),
  merge_ready       integer     NOT NULL CHECK (merge_ready >= 0),
  superseded        integer     NOT NULL CHECK (superseded >= 0),
  release           integer     NOT NULL CHECK (release >= 0),
  ignored           integer     NOT NULL CHECK (ignored >= 0),
  listed            integer     NOT NULL CHECK (listed >= 0),
  listed_draft      integer     NOT NULL CHECK (listed_draft >= 0),
  listed_conflict   integer     NOT NULL CHECK (listed_conflict >= 0),
  listed_red        integer     NOT NULL CHECK (listed_red >= 0),
  listed_ready      integer     NOT NULL CHECK (listed_ready >= 0),
  listed_waiting    integer     NOT NULL CHECK (listed_waiting >= 0),
  listed_superseded integer     NOT NULL CHECK (listed_superseded >= 0),
  state_open        integer     NOT NULL CHECK (state_open >= 0),
  state_conflict    integer     NOT NULL CHECK (state_conflict >= 0),
  state_red         integer     NOT NULL CHECK (state_red >= 0),
  state_ready       integer     NOT NULL CHECK (state_ready >= 0),
  state_review      integer     NOT NULL CHECK (state_review >= 0),
  state_progress    integer     NOT NULL CHECK (state_progress >= 0),
  stored_at         timestamptz NOT NULL,
  CONSTRAINT core_pull_count_once UNIQUE NULLS NOT DISTINCT (org_id, repo_id, user_id)
);

INSERT INTO hub.core_pull_count (org_id, repo_id, open, draft, conflict, red, merge_ready, superseded, release, ignored,
    listed, listed_draft, listed_conflict, listed_red, listed_ready, listed_waiting, listed_superseded,
    state_open, state_conflict, state_red, state_ready, state_review, state_progress, stored_at)
  SELECT r.org_id, r.id,
    count(*) FILTER (WHERE p.counted),
    count(*) FILTER (WHERE p.counted AND p.class = 'draft'),
    count(*) FILTER (WHERE p.counted AND p.class = 'conflict'),
    count(*) FILTER (WHERE p.counted AND p.class = 'red'),
    count(*) FILTER (WHERE p.counted AND p.shown_merge_ready),
    count(*) FILTER (WHERE p.counted AND p.class = 'superseded'),
    count(*) FILTER (WHERE p.release),
    0,
    count(*) FILTER (WHERE NOT p.release),
    count(*) FILTER (WHERE NOT p.release AND p.shown_class = 'draft'),
    count(*) FILTER (WHERE NOT p.release AND p.shown_class = 'conflict'),
    count(*) FILTER (WHERE NOT p.release AND p.shown_class = 'red'),
    count(*) FILTER (WHERE NOT p.release AND p.shown_class = 'merge_ready'),
    count(*) FILTER (WHERE NOT p.release AND p.shown_class = 'waiting'),
    count(*) FILTER (WHERE NOT p.release AND p.shown_class = 'superseded'),
    count(*) FILTER (WHERE NOT p.release),
    count(*) FILTER (WHERE NOT p.release AND p.state = 'conflict'),
    count(*) FILTER (WHERE NOT p.release AND p.state = 'red'),
    count(*) FILTER (WHERE NOT p.release AND p.state = 'ready'),
    count(*) FILTER (WHERE NOT p.release AND p.state = 'review'),
    count(*) FILTER (WHERE NOT p.release AND p.state = 'progress'),
    now()
  FROM hub.core_repo r
    LEFT JOIN (SELECT o.repo_id, o.counted, o.release, o.class, o.shown_class, o.shown_merge_ready,
        CASE WHEN o.mergeable = 'conflict' THEN 'conflict' WHEN o.ci = 'failure' THEN 'red'
          WHEN o.shown_merge_ready THEN 'ready'
          WHEN NOT o.draft OR (o.review1_on_head AND o.review1_result IS NOT NULL) THEN 'review'
          ELSE 'progress' END AS state
      FROM hub.core_pull o WHERE o.state = 'open') p ON p.repo_id = r.id
  WHERE r.unlisted_at IS NULL AND r.coordinated
  GROUP BY r.org_id, r.id;

INSERT INTO hub.core_pull_count (org_id, open, draft, conflict, red, merge_ready, superseded, release, ignored,
    listed, listed_draft, listed_conflict, listed_red, listed_ready, listed_waiting, listed_superseded,
    state_open, state_conflict, state_red, state_ready, state_review, state_progress, stored_at)
  SELECT n.org_id, sum(n.open), sum(n.draft), sum(n.conflict), sum(n.red), sum(n.merge_ready), sum(n.superseded),
    sum(n.release), 0, sum(n.listed), sum(n.listed_draft), sum(n.listed_conflict), sum(n.listed_red),
    sum(n.listed_ready), sum(n.listed_waiting), sum(n.listed_superseded), sum(n.state_open), sum(n.state_conflict),
    sum(n.state_red), sum(n.state_ready), sum(n.state_review), sum(n.state_progress), now()
  FROM hub.core_pull_count n GROUP BY n.org_id;

REVOKE ALL ON hub.core_pull_count FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_count TO {writer};
