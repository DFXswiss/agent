-- 20261227154315_core_pull_build_hour: every build of merge facts per hour by why it ran, what the mirror proved, its end and its requests (ADR-2939)
-- requires: 20261215213012_core_pull_facts
--
-- `hub.github_call_hour` counts the hub's requests to GitHub per job, endpoint and outcome. It cannot say which builds
-- of the facts of a merge spend them. `core_pull_build_hour` adds up every build the hub starts, and every renewal
-- without a build, per hour by the job, the trigger, what the webhook mirror gave, the first reason it gave no more,
-- the facts it left to GitHub and the outcome, with the builds and their requests: all, the ones GitHub counted and
-- the free ones (`304`).
--
-- The labels are fixed words of the hub (`agent_hub.automerge.buildhours`), never a repository, a number or a name. The
-- job `automerge.build_hours` writes them; an update only adds, and no row is deleted (E-66). The table starts empty.

CREATE TABLE hub.core_pull_build_hour (
  hour          timestamptz NOT NULL CHECK (date_trunc('hour', hour) = hour),
  job           text        NOT NULL CHECK (job IN ('pulls.read', 'pulls.ready')),
  trigger       text        NOT NULL CHECK (trigger IN ('retry', 'moved', 'changed', 'aged', 'renewal', 'asked')),
  mirror        text        NOT NULL CHECK (mirror IN ('whole', 'part', 'checks', 'none')),
  reason        text        NOT NULL CHECK (reason IN ('', 'off', 'unfinished', 'projecting', 'unread',
    'not_reconciled', 'rebuild', 'no_row', 'gap', 'open_reason', 'late', 'disagree', 'unopened', 'floor', 'unlisted',
    'lost', 'behind', 'rows')),
  missing       text        NOT NULL CHECK (missing = ''
    OR missing ~ '^(comments|reviews|timeline|head|flows)(,(comments|reviews|timeline|head|flows))*$'),
  outcome       text        NOT NULL CHECK (outcome IN ('kept', 'renewed', 'superseded', 'moved', 'failed', 'held')),
  builds        bigint      NOT NULL CHECK (builds >= 0),
  requests      bigint      NOT NULL CHECK (requests >= 0),
  counted       bigint      NOT NULL CHECK (counted >= 0),
  not_modified  bigint      NOT NULL CHECK (not_modified >= 0),
  CHECK (counted + not_modified <= requests),
  CHECK ((mirror = 'whole') = (reason = '')),
  CHECK ((mirror = 'part') = (missing <> '')),
  PRIMARY KEY (hour, job, trigger, mirror, reason, missing, outcome)
);

REVOKE ALL ON hub.core_pull_build_hour FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_build_hour TO {writer};
