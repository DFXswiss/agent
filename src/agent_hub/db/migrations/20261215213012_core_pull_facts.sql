-- 20261215213012_core_pull_facts: the facts of auto-merge the hub builds itself for the pull requests of the core repositories (ADR-1316 P5, ADR-695, ADR-1137)
-- requires: 20261215194512_auto_merge_read_reasons
--
-- The hub builds the facts of auto-merge of a core repository's pull request with its own read-only App
-- (`agent_hub.automerge.hubfacts`), instead of the watching device with the shared installation. One row per pull
-- request: the head and base they were built for, the facts in the words of the facts contract (flags, states, counts,
-- the head's time, the merge methods; never a name, path or text), the check runs and statuses of the head and
-- GitHub's merge commit (names and states only, for a link's named checks), the time of the build and of the reader's
-- read of the pull request it followed, or the code of the failure that left no facts (the facts of the last build
-- stay, the decision takes them only for the same head). In the clear like every column of ADR-1137 section 8.
--
-- The hub does not delete (E-66): an overwritten row is kept by `hub.keep_row()`; a build that changes nothing but its
-- times keeps no version (bump columns).

CREATE TABLE hub.core_pull_facts (
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  number        integer     NOT NULL CHECK (number > 0),
  org_id        uuid        NOT NULL,
  head_sha      text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  base_ref      text        CHECK (octet_length(base_ref) BETWEEN 1 AND 255),
  facts         jsonb       CHECK (jsonb_typeof(facts) = 'object'),
  lists         jsonb       CHECK (jsonb_typeof(lists) = 'object'),
  failure       text        CHECK (failure ~ '^[a-z_]{{1,32}}$'),
  built_at      timestamptz NOT NULL,
  pull_read_at  timestamptz NOT NULL,
  PRIMARY KEY (repo_id, number),
  CHECK ((head_sha IS NULL) = (facts IS NULL) AND (facts IS NULL) = (lists IS NULL) AND (facts IS NULL) = (base_ref IS NULL)),
  CHECK (facts IS NOT NULL OR failure IS NOT NULL)
);

CREATE INDEX core_pull_facts_built ON hub.core_pull_facts (built_at);

CREATE TRIGGER core_pull_facts_history AFTER UPDATE OR DELETE ON hub.core_pull_facts
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '', 'built_at,pull_read_at');

-- The hub's decision keeps the head of its facts in the clear beside the head key (`hub.auto_merge_state.head_sha`):
-- the orders and the notices name it, so the device checks the head under the merge lock and writes it without a
-- key of its own. Null for a row a previous hub decided on a device's facts. Additive: the previous hub code ignores
-- the column.
ALTER TABLE hub.auto_merge_state ADD COLUMN head_sha text CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$');

REVOKE ALL ON hub.core_pull_facts FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_facts TO {writer};
