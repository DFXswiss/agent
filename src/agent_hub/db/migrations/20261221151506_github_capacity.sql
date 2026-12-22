-- 20261221151506_github_capacity: the GitHub consumption per credential and hour, and the count of every GitHub quota wait (ADR-1914)
-- requires: 20261212160512_github_budgets
--
-- The owner's rule of 2026-12-21: no task may ever be slowed by a GitHub quota; every wait for one is a defect. The
-- hub measures what each credential consumes per hour against the real limit GitHub names
-- (`GET /v1/platform/github-capacity`, `agent_hub.github_budgets.capacity`) and counts every wait as a defect
-- (`agent_hub.github_budgets.defects`, the audit action `github.quota_wait`, the textfile counter
-- `agent_hub_github_quota_waits_total`).
--
-- `hub.github_budget_hour` adds the executors' reports up per identity, resource and hour as
-- `hub.github_budget_count` does per minute (an update adds counts and holds and takes the longer hold), but keeps the
-- limit and remaining of the one word that named the highest consumption (limit minus remaining, `store.HOUR_UPSERT`),
-- so an hour never measures one window's remaining against another window's limit; the capacity view reads at most
-- one row per budget and hour instead of sixty.
-- A report's word (limit, remaining) counts for an hour only while its window touches the hour (`store.touches` in the
-- fold's `store._Pass.words`): an
-- executor reports every budget it ever saw, also one whose window ended long ago, and that old word must not read as
-- consumption of every later hour. The table starts empty: the minute rows kept since 2026-12-12 cannot tell a word
-- of an ended window from a live one (they keep no reset), so they are not copied. `limit_live` says whether the
-- hour's limit and remaining come from a word whose window touches the hour: a row an older word created (with its
-- counts and holds only) has false, and the first such word replaces its limit and remaining, so an old, higher
-- limit never stays as the hour's limit when GitHub lowered it (`store.HOUR_UPSERT`).
--
-- `hub.github_quota_wait` counts the waits per identity, resource and lane: the requests a report names as held per
-- lane (`write`, `read`, `background`), and the waits a runner reports for the operations of a session
-- (`session_wait` with `cause: github_quota`, lane `operation`, identity and resource `any`: that report names no
-- credential). An update only adds. No row of either table is deleted (E-66).

CREATE TABLE hub.github_budget_hour (
  identity            text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource            text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  hour                timestamptz NOT NULL CHECK (date_trunc('hour', hour) = hour),
  rate_limit          integer     NOT NULL CHECK (rate_limit > 0),
  remaining_min       integer     NOT NULL CHECK (remaining_min >= 0),
  counted_write       bigint      NOT NULL DEFAULT 0 CHECK (counted_write >= 0),
  counted_read        bigint      NOT NULL DEFAULT 0 CHECK (counted_read >= 0),
  counted_background  bigint      NOT NULL DEFAULT 0 CHECK (counted_background >= 0),
  held_write          bigint      NOT NULL DEFAULT 0 CHECK (held_write >= 0),
  held_read           bigint      NOT NULL DEFAULT 0 CHECK (held_read >= 0),
  held_background     bigint      NOT NULL DEFAULT 0 CHECK (held_background >= 0),
  longest_write       integer     NOT NULL DEFAULT 0 CHECK (longest_write >= 0),
  longest_read        integer     NOT NULL DEFAULT 0 CHECK (longest_read >= 0),
  longest_background  integer     NOT NULL DEFAULT 0 CHECK (longest_background >= 0),
  limit_live          boolean     NOT NULL DEFAULT true,
  PRIMARY KEY (identity, resource, hour)
);
CREATE INDEX github_budget_hour_hour ON hub.github_budget_hour (hour);

CREATE TABLE hub.github_quota_wait (
  identity    text        NOT NULL CHECK (identity = 'any' OR identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource    text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  lane        text        NOT NULL CHECK (lane IN ('write', 'read', 'background', 'operation')),
  waits       bigint      NOT NULL CHECK (waits >= 0),
  longest_s   integer     NOT NULL CHECK (longest_s >= 0),
  first_at    timestamptz NOT NULL,
  last_at     timestamptz NOT NULL,
  PRIMARY KEY (identity, resource, lane)
);

-- `hub.github_limit_change` keeps every change of the limit GitHub names for an identity and resource
-- (`x-ratelimit-limit` of the resource): a report whose limit differs from the newest row adds one, so a change of
-- an installation's limit (GitHub raises it with the repositories and users of the organization) is visible over
-- time. Only a word of a window that has not ended counts (`store.LIMIT_CHANGE`), so an idle reporter's old word
-- never writes rows that alternate with a live one. It starts empty for the same reason as the hour table.
CREATE TABLE hub.github_limit_change (
  identity    text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource    text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  at          timestamptz NOT NULL,
  rate_limit  integer     NOT NULL CHECK (rate_limit > 0),
  PRIMARY KEY (identity, resource, at)
);
CREATE INDEX github_limit_change_at ON hub.github_limit_change (at);

-- `hub.github_budget_report` holds each executor report until its fold (ADR-1914 section 2b): the request of
-- `POST /v1/device/github-budgets` writes only what ADR-1051 wrote and this one row; the job `github_budgets.fold`
-- folds it into the hours, the changes of the limit, the breakdown and the defects of its holds, and deletes the row in
-- the same transaction - the owner's explicit exception to E-66 of 2026-12-22 for exactly these rows (ADR-1914 gap G6,
-- KONZEPT part D): what a row held is in the tables the fold wrote. So the table holds only the reports not folded yet,
-- read in the order of the primary key. `budgets` holds each budget's word, figures and breakdown in a compact list
-- form (`store._kept`).
CREATE TABLE hub.github_budget_report (
  id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  device_id    uuid        NOT NULL REFERENCES hub.device (id),
  received_at  timestamptz NOT NULL,
  budgets      jsonb       NOT NULL CHECK (jsonb_typeof(budgets) = 'array')
);

REVOKE ALL ON hub.github_budget_report FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.github_budget_report TO {writer};
-- the row lock of the fold's `FOR UPDATE SKIP LOCKED` needs an UPDATE right on one column, here only on `id`; an
-- explicit value of the identity is refused, but `SET id = DEFAULT` would renumber a row, so the trigger below refuses
-- every UPDATE of the table (a row lock fires no trigger): a report is inserted, locked and deleted, never changed
GRANT UPDATE (id) ON hub.github_budget_report TO {writer};
CREATE TRIGGER github_budget_report_no_update BEFORE UPDATE ON hub.github_budget_report
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.github_budget_report ENABLE ALWAYS TRIGGER github_budget_report_no_update;
REVOKE ALL ON hub.github_limit_change FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_limit_change TO {writer};
REVOKE ALL ON hub.github_budget_hour FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_budget_hour TO {writer};
REVOKE ALL ON hub.github_quota_wait FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_quota_wait TO {writer};
