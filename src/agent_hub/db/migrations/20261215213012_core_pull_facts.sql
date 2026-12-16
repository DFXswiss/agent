-- 20261215213012_core_pull_facts: the facts of auto-merge the hub builds itself for the pull requests of the core repositories (ADR-1316 P5, ADR-695, ADR-1137)
-- requires: 20261215194512_auto_merge_read_reasons
--
-- The hub builds the facts of auto-merge of a core repository's pull request with its own read-only App
-- (`agent_hub.automerge.hubfacts`), instead of the watching device with the shared installation. One row per pull
-- request: the head and base they were built for, the facts in the words of the facts contract (flags, states, counts,
-- the head's time, the merge methods; never a name, path or text), whether the check runs and statuses of the head and
-- of GitHub's merge commit read (`checks_read`) and the merge commit's SHA (`merge_sha`; its check runs and statuses are
-- kept once, as `hub.core_check` rows of that SHA, E-67, never as a copy here), the time of the build
-- (`built_at`) and the reader's time of the pull request's row it followed (`source_read_at`), or the code of the
-- failure that left no facts. In the clear like every column of ADR-1137 section 8.
--
-- `hub.core_pull.changed_at` is the reader's time of the newest change of the pull request, of a check run or status of
-- its head or of one of its A38 review comments (a write that changes only the read times changes nothing). The
-- triggers `core_pull_changed` (on `hub.core_pull`) and `core_pull_changed_by` (on `hub.core_check` and
-- `hub.core_review`) set it for every writer - the reader's reconciliation and reads (`agent_hub.pulls.store`) and the
-- webhook hand-off (`agent_hub.pulls.handoff`) - from the written row's `read_at`, the hub's time of the write. Facts
-- built before such a change are stale: the decision does not take them (`hubfacts.kept`), and the reader builds them
-- again (`hubfacts.due`). Rows written before this migration take their `read_at`.
--
-- The hub does not delete (E-66): an overwritten row is kept by `hub.keep_row()`; a build that changes nothing but its
-- times keeps no version (bump columns), and `changed_at` is a bump column of `hub.core_pull`.

CREATE TABLE hub.core_pull_facts (
  repo_id         uuid        NOT NULL REFERENCES hub.core_repo (id),
  number          integer     NOT NULL CHECK (number > 0),
  org_id          uuid        NOT NULL,
  head_sha        text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  base_ref        text        CHECK (octet_length(base_ref) BETWEEN 1 AND 255),
  facts           jsonb       CHECK (jsonb_typeof(facts) = 'object'),
  checks_read     boolean,
  merge_sha       text        CHECK (merge_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  failure         text        CHECK (failure ~ '^[a-z_]{{1,32}}$'),
  built_at        timestamptz NOT NULL,
  source_read_at  timestamptz NOT NULL,
  PRIMARY KEY (repo_id, number),
  CHECK ((head_sha IS NULL) = (facts IS NULL) AND (facts IS NULL) = (checks_read IS NULL)
    AND (facts IS NULL) = (base_ref IS NULL)),
  CHECK (facts IS NOT NULL OR failure IS NOT NULL)
);

CREATE INDEX core_pull_facts_built ON hub.core_pull_facts (built_at);

CREATE TRIGGER core_pull_facts_history AFTER UPDATE OR DELETE ON hub.core_pull_facts
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,number', '', '', '', 'built_at,source_read_at');

-- The hub's decision keeps the head of its facts in the clear beside the head key (`hub.auto_merge_state.head_sha`):
-- the orders and the notices name it, so the device checks the head under the merge lock and writes it without a
-- key of its own. Null for a row a previous hub decided on a device's facts. Additive: the previous hub code ignores
-- the column.
ALTER TABLE hub.auto_merge_state ADD COLUMN head_sha text CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$');

-- The time of the newest change of a core pull request (header). Additive: the previous hub code neither writes nor
-- reads it; the triggers keep it for its writes as well.
ALTER TABLE hub.core_pull ADD COLUMN changed_at timestamptz;
UPDATE hub.core_pull SET changed_at = read_at;

CREATE FUNCTION hub.core_pull_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.changed_at := COALESCE(NEW.changed_at, NEW.read_at);
  ELSIF (to_jsonb(NEW) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at'])
      IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at']) THEN
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.read_at);
  ELSE
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.changed_at);  -- a check or review comment set it, never back
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_changed() FROM PUBLIC;
CREATE TRIGGER core_pull_changed BEFORE INSERT OR UPDATE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.core_pull_changed();

CREATE FUNCTION hub.core_pull_changed_by() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;  -- a restore writes `changed_at` as it was kept
  END IF;
  IF TG_TABLE_NAME = 'core_check' THEN
    IF TG_OP = 'UPDATE' AND (NEW.status, NEW.conclusion) IS NOT DISTINCT FROM (OLD.status, OLD.conclusion) THEN
      RETURN NULL;
    END IF;
    UPDATE hub.core_pull SET changed_at = NEW.read_at
      WHERE repo_id = NEW.repo_id AND head_sha = NEW.head_sha AND (changed_at IS NULL OR changed_at < NEW.read_at);
    RETURN NULL;
  END IF;
  IF TG_OP = 'UPDATE' AND (NEW.run, NEW.head_sha, NEW.result, NEW.defects)
      IS NOT DISTINCT FROM (OLD.run, OLD.head_sha, OLD.result, OLD.defects) THEN
    RETURN NULL;
  END IF;
  UPDATE hub.core_pull SET changed_at = NEW.read_at
    WHERE repo_id = NEW.repo_id AND number = NEW.number AND (changed_at IS NULL OR changed_at < NEW.read_at);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_changed_by() FROM PUBLIC;
CREATE TRIGGER core_check_changed AFTER INSERT OR UPDATE ON hub.core_check
  FOR EACH ROW EXECUTE FUNCTION hub.core_pull_changed_by();
CREATE TRIGGER core_review_changed AFTER INSERT OR UPDATE ON hub.core_review
  FOR EACH ROW EXECUTE FUNCTION hub.core_pull_changed_by();

DROP TRIGGER core_pull_history ON hub.core_pull;
CREATE TRIGGER core_pull_history AFTER UPDATE OR DELETE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at,written_by,delivery_seq,claimed,changed_at');

REVOKE ALL ON hub.core_pull_facts FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_facts TO {writer};
