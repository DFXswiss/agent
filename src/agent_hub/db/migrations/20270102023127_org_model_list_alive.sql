-- 20270102023127_org_model_list_alive: the mark by which the jobs of the model lists say that they live, so a list stays answered while they do
-- requires: 20270101113202_org_model_list
--
-- `GET /v1/orgs/{{org}}/models` answered a row of `hub.org_model_list` only while it was younger than five minutes, so
-- that a list from before an outage of the jobs never stands as current (ADR-5092). How many rows the job `models.lists`
-- computes in five minutes depends on the number of pairs and its pauses: on a hub with more pairs than that, rows
-- grew older than five minutes while the job worked, and their lists were empty without any event (ADR-5092,
-- decision 14).
--
-- The one row of `org_model_list_alive` says instead whether the jobs live: the job `models.lists` stores the hub clock
-- as `alive_at` at the beginning of every pass, and within a long pass once a minute. `since` is the time from which
-- `alive_at` was never older than five minutes: a pass that finds it older sets `since` to its own time, because
-- nobody computed anything in between. The request answers a row older than five minutes while `alive_at` is younger
-- than that and the row is not from before `since` (`agent_hub.models.lists.ANSWERED`).
--
-- No row is seeded: the first pass of the job inserts it, with `since` five minutes before its own time, which keeps
-- answered exactly the rows their age answered until then. The hub does not delete (E-66): the row is overwritten by
-- each pass. Derived and hub-wide, no organization's data, so no export carries it; a restored hub begins it anew and
-- computes every row again.
--
-- Additive: the previous hub code starts on this schema and never reads the new table.

CREATE TABLE hub.org_model_list_alive (
  only_row boolean     PRIMARY KEY DEFAULT true CHECK (only_row),
  since    timestamptz NOT NULL,
  alive_at timestamptz NOT NULL CHECK (alive_at >= since)
);

REVOKE ALL ON hub.org_model_list_alive FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.org_model_list_alive TO {writer};
