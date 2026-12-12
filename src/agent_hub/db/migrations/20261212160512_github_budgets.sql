-- 20261212160512_github_budgets: the GitHub budgets the central executors report, for one view per identity (ADR-1051)
--
-- Every central executor reports its GitHub budgets every few seconds (`POST /v1/device/github-budgets`,
-- `agent_hub.github_budgets`): per identity (an App installation, an account; a digest for any other rate gate) and
-- resource, GitHub's last word to it and what it counted and held per lane since its last report. The hub merges them
-- into one view per identity and resource and answers it with the floors of the lanes.
--
-- `hub.github_budget_word` keeps each device's newest word on a budget (overwritten by the next report; rule E-66: the
-- minute rows below keep each minute's lowest remaining, so nothing informative is lost). `hub.github_budget_count`
-- adds the reports up per identity, resource and minute: an update only adds, takes the longer hold or the lower
-- remaining. `hub.github_budget_window` keeps the sessions of every device that spent a request of their own in a
-- window, for the fair share across the devices: an update only adds sessions. No row is deleted.

CREATE TABLE hub.github_budget_word (
  device_id    uuid        NOT NULL REFERENCES hub.device (id),
  identity     text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource     text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  rate_limit   integer     NOT NULL CHECK (rate_limit > 0),
  remaining    integer     NOT NULL CHECK (remaining >= 0),
  reset_at     timestamptz NOT NULL,
  seen_at      timestamptz NOT NULL,
  received_at  timestamptz NOT NULL,
  PRIMARY KEY (identity, resource, device_id)
);

CREATE TABLE hub.github_budget_count (
  identity            text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource            text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  minute              timestamptz NOT NULL CHECK (date_trunc('minute', minute) = minute),
  rate_limit          integer     NOT NULL CHECK (rate_limit > 0),
  remaining_min       integer     NOT NULL CHECK (remaining_min >= 0),
  counted_write       integer     NOT NULL DEFAULT 0 CHECK (counted_write >= 0),
  counted_read        integer     NOT NULL DEFAULT 0 CHECK (counted_read >= 0),
  counted_background  integer     NOT NULL DEFAULT 0 CHECK (counted_background >= 0),
  held_write          integer     NOT NULL DEFAULT 0 CHECK (held_write >= 0),
  held_read           integer     NOT NULL DEFAULT 0 CHECK (held_read >= 0),
  held_background     integer     NOT NULL DEFAULT 0 CHECK (held_background >= 0),
  longest_write       integer     NOT NULL DEFAULT 0 CHECK (longest_write >= 0),
  longest_read        integer     NOT NULL DEFAULT 0 CHECK (longest_read >= 0),
  longest_background  integer     NOT NULL DEFAULT 0 CHECK (longest_background >= 0),
  PRIMARY KEY (identity, resource, minute)
);
CREATE INDEX github_budget_count_minute ON hub.github_budget_count (minute);

CREATE TABLE hub.github_budget_window (
  identity  text        NOT NULL CHECK (identity ~ '^((account|installation|app):[0-9]{{1,20}}|key:[0-9a-f]{{32}})$'),
  resource  text        NOT NULL CHECK (resource ~ '^[a-z_]{{1,32}}$'),
  reset_at  timestamptz NOT NULL,
  sessions  uuid[]      NOT NULL DEFAULT '{{}}',
  PRIMARY KEY (identity, resource, reset_at)
);

REVOKE ALL ON hub.github_budget_word FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_budget_word TO {writer};
REVOKE ALL ON hub.github_budget_count FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_budget_count TO {writer};
REVOKE ALL ON hub.github_budget_window FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.github_budget_window TO {writer};
